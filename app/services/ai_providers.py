"""租户 AI 连接、模型目录和凭据边界；不从消息或能力配置借用密钥。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.orm import Session, load_only

from app.models.entities import AiProvider, Chatroom, TenantAiSetting
from app.services.group_features.ai_chat import get_override
from app.services.plugin_runtime.http_client import (
    PluginHttpClient, PluginHttpError, PluginHttpRedirectError, PluginHttpResponseTooLarge, PluginHttpTimeoutError,
)
from app.services.security import decrypt_secret, encrypt_secret

MAX_MODELS = 500


@dataclass(frozen=True)
class ModelConfig:
    api_base: str
    model: str
    api_key: str = field(repr=False)


def model_name(value: str) -> str:
    name = str(value or "").strip()
    if len(name) > 100 or any(character.isspace() or not character.isprintable() for character in name):
        raise ValueError("模型名称不能超过 100 个字符，且不能包含空白或控制字符")
    return name


def _model_list(value) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_MODELS:
        raise ValueError("模型列表最多允许 500 项")
    return sorted({model_name(item) for item in value if isinstance(item, str) and item.strip()})


def stored_models(value: str) -> list[str]:
    try:
        return _model_list(json.loads(value or "[]"))
    except (ValueError, TypeError):
        return []


def available_models(provider: AiProvider) -> list[str]:
    return sorted(set(stored_models(provider.models_json) + stored_models(provider.manual_models_json)))


def list_providers(db: Session) -> list[AiProvider]:
    return list(db.scalars(select(AiProvider).order_by(AiProvider.name, AiProvider.id)))


def get_provider(db: Session, provider_id: int) -> AiProvider:
    if not isinstance(provider_id, int) or not 0 < provider_id <= 2_147_483_647:
        raise ValueError("请选择有效的 AI 供应商")
    provider = db.get(AiProvider, provider_id)
    if provider is None:
        raise ValueError("AI 供应商不存在或不属于当前租户")
    return provider


def ready(provider: AiProvider | None, tenant_id: int) -> bool:
    return bool(provider and provider.tenant_id == tenant_id and provider.enabled and provider.api_base and provider.api_key_encrypted)


def snapshot(provider: AiProvider | None, tenant_id: int, model: str) -> ModelConfig | None:
    """在会话内取纯数据，慢请求只使用副本；外租户关系和停用连接均不降级。"""

    if not ready(provider, tenant_id) or not model:
        return None
    try:
        name = model_name(model)
    except ValueError:
        return None
    secret = decrypt_secret(provider.api_key_encrypted) or ""
    return ModelConfig(provider.api_base, name, secret) if secret else None


def validate_selection(db: Session, provider_id, model: str, *, required: bool = False) -> tuple[int | None, str]:
    try:
        selected = int(provider_id) if provider_id not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        raise ValueError("请选择有效的 AI 供应商") from None
    name = model_name(model)
    if selected is not None:
        provider = get_provider(db, selected)
        if required and not ready(provider, provider.tenant_id):
            raise ValueError("所选 AI 供应商已停用或尚未配置密钥")
        if not name:
            raise ValueError("选择供应商后请同时选择或填写模型")
    if required and not (selected and name):
        raise ValueError("启用该能力前请选择供应商和模型")
    return selected, name


def save_provider(db: Session, *, provider_id: int | None, name: str, api_base: str, api_key: str,
                  enabled: bool, manual_models: str | None = None, clear_key: bool = False,
                  expected_revision: int | None = None) -> AiProvider:
    """改地址不沿用旧密钥；先完成所有验证，错误不会修改当前对象。"""

    provider = get_provider(db, provider_id) if provider_id is not None else None
    title, address, secret = name.strip(), api_base.strip().rstrip("/"), api_key.strip()
    if not title or len(title) > 100:
        raise ValueError("供应商名称必填且不能超过 100 个字符")
    try:
        parsed = urlsplit(address)
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None and parsed.password is None and not parsed.query and not parsed.fragment
        parsed.port
    except ValueError:
        valid = False
    if not valid or len(address) > 255 or any(character.isspace() or not character.isprintable() for character in address):
        raise ValueError("接口地址必须是无账号、查询参数的 HTTP(S) API 地址")
    if clear_key and secret:
        raise ValueError("请勿同时填写并清除密钥")
    encrypted = provider.api_key_encrypted if provider and provider.api_base == address and not clear_key else None
    if secret:
        encrypted = encrypt_secret(secret)
    if enabled and not encrypted:
        raise ValueError("启用供应商前请填写密钥；更换接口地址需重新填写密钥")
    models = _model_list(manual_models.strip().splitlines()) if manual_models is not None else None
    duplicate = db.scalar(select(AiProvider.id).where(AiProvider.name == title, AiProvider.id != (provider_id or 0)))
    if duplicate:
        raise ValueError("供应商名称已存在")
    values = dict(name=title, api_base=address, api_key_encrypted=encrypted, enabled=bool(enabled))
    if provider is None or provider.api_base != address or secret or clear_key:
        values["models_json"] = "[]"
    if models is not None:
        values["manual_models_json"] = json.dumps(models, ensure_ascii=False)
    if provider is not None:
        revision = provider.revision if expected_revision is None else expected_revision
        _update_at_revision(db, provider.id, revision, "供应商配置已改变，请重新打开连接设置", **values)
        return provider
    provider = AiProvider(**values)
    db.add(provider)
    db.flush()
    return provider


def fetch_models(config: ModelConfig) -> list[str]:
    """仅请求配置地址的模型目录；无生成费用，不跟随携带密钥的重定向。"""

    try:
        response = PluginHttpClient().request("GET", config.api_base + "/models",
            headers={"Authorization": f"Bearer {config.api_key}", "Accept": "application/json"},
            connect_timeout_seconds=15, total_timeout_seconds=15, max_response_bytes=2 * 1024 * 1024, max_redirects=0)
    except PluginHttpTimeoutError:
        raise ValueError("模型目录请求超时，请检查供应商服务后重试") from None
    except PluginHttpRedirectError:
        raise ValueError("接口返回重定向，请填写最终的 API 根地址") from None
    except PluginHttpResponseTooLarge:
        raise ValueError("模型目录响应超过 2 MiB，可以手动填写模型 ID") from None
    except (PluginHttpError, ValueError, UnicodeError):
        raise ValueError("无法连接供应商，请检查接口地址和网络") from None
    status = response.status_code
    if status in {401, 403}:
        raise ValueError(f"目录请求被拒绝（HTTP {status}），请检查密钥或访问权限")
    if status in {404, 405, 501}:
        raise ValueError(f"目录接口不可用（HTTP {status}），请检查 API 根地址，或手动添加模型")
    if status == 429:
        raise ValueError("目录请求受限（HTTP 429），请检查额度或稍后重试")
    if 300 <= status < 400:
        raise ValueError("接口返回重定向，请填写最终的 API 根地址")
    if not 200 <= status < 300:
        raise ValueError(f"目录请求失败（HTTP {status}），请检查供应商服务")
    try:
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise ValueError
        # 只保留有效模型 ID，不采信目录中的能力声明。
        models = set()
        for item in data:
            try:
                name = model_name(item["id"]) if isinstance(item, dict) and isinstance(item.get("id"), str) else ""
            except ValueError:
                continue
            if name:
                models.add(name)
            if len(models) >= MAX_MODELS:
                break
        if data and not models:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("目录响应缺少有效的模型列表，可以手动填写模型 ID") from None
    return sorted(models)


def save_models(db: Session, provider_id: int, revision: int, models: list[str]) -> None:
    """条件更新阻止慢刷新覆盖已经修改的连接，校验与写入不可分成两步。"""

    _update_at_revision(db, provider_id, revision, "供应商配置已改变，请重新刷新模型",
        models_json=json.dumps(_model_list(models), ensure_ascii=False))


def _update_at_revision(db: Session, provider_id: int, revision: int, stale_message: str, **values) -> None:
    result = db.execute(update(AiProvider).where(AiProvider.id == provider_id, AiProvider.revision == revision)
        .values(**values, revision=revision + 1))
    if result.rowcount != 1:
        raise ValueError(stale_message)


def update_manual_models(db: Session, provider: AiProvider, revision: int, operation: str, *, original: str, entry: str) -> int:
    """只维护手动目录；接口目录和已绑定的能力配置由各自入口维护。"""

    models = set(stored_models(provider.manual_models_json))
    if operation == "add":
        additions = set(_model_list(entry.strip().splitlines()))
        if not additions:
            raise ValueError("请至少输入一个模型 ID")
        count = len(additions - models)
        if not count:
            raise ValueError("输入的模型已在手动目录中")
        models.update(additions)
    elif operation in {"edit", "remove"}:
        if original not in models:
            raise ValueError("这条手动模型已不存在，请刷新后重试")
        models.remove(original)
        if operation == "edit":
            replacement = model_name(entry)
            if not replacement:
                raise ValueError("请输入模型 ID")
            if replacement in models:
                raise ValueError("这个模型 ID 已在手动目录中")
            models.add(replacement)
        count = 1
    else:
        raise ValueError("请选择有效的模型操作")
    _update_at_revision(db, provider.id, revision, "模型目录已改变，请重新打开模型管理",
        manual_models_json=json.dumps(_model_list(list(models)), ensure_ascii=False))
    return count


def provider_references(db: Session, provider_id: int) -> tuple[list[tuple[str, str]], dict[str, int]]:
    """汇总能力选择和群内显式覆盖，包括已暂时关闭的配置。"""

    setting = db.scalar(select(TenantAiSetting).limit(1))
    capabilities = []
    if setting:
        for title, selected, model in (
            ("对话", setting.provider_id, setting.model),
            ("视觉", setting.vision_provider_id, setting.vision_model),
            ("绘图", setting.image_provider_id, setting.image_model),
        ):
            if selected == provider_id:
                capabilities.append((title, model))

    groups: dict[str, int] = {}
    rooms = select(Chatroom).options(load_only(Chatroom.extra_json)).where(Chatroom.extra_json.contains('"ai_chat"'))
    for room in db.scalars(rooms):
        try:
            override = get_override(room)
        except (AttributeError, TypeError):
            continue
        selected = override.provider_id if override.provider_id is not None else (setting.provider_id if setting else None)
        if selected == provider_id and (override.provider_id is not None or override.model):
            groups[override.model] = groups.get(override.model, 0) + 1
    return capabilities, groups


def delete_provider(db: Session, provider: AiProvider) -> None:
    """正在使用的供应商不能删除；停用不会自动切到别人的连接。"""

    capabilities, groups = provider_references(db, provider.id)
    if capabilities or groups:
        raise ValueError("供应商仍被 AI 助手或群使用，请先更换对应选择")
    db.delete(provider)
    db.flush()


def public_catalog(db: Session) -> list[dict]:
    """浏览器只获得选择所需字段，绝不序列化 ORM 对象或加密密钥。"""

    return [{"id": provider.id, "name": provider.name, "enabled": provider.enabled,
             "models": available_models(provider)} for provider in list_providers(db)]
