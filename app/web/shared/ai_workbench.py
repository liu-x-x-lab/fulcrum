"""AI 助手一体化工作台的共享上下文组装；能力配置、模型服务与响应记录共用同一真相源。"""

from __future__ import annotations

from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenant_context import require_tenant_id
from app.core.time import format_shanghai_time
from app.models.entities import AiDecision, AiProvider, TenantAiSetting
from app.services import ai_chat, ai_dispatch, ai_memory, ai_providers
from app.services.saas_auth import has_tenant_role
from app.services.tenant_admin import TenantPolicyError, require_tenant_mutation_allowed

VALID_TABS = ("capabilities", "providers", "memories", "logs")
_UNSET = object()

PERSONA_PRESETS: tuple[dict[str, str], ...] = (
    {
        "key": "general",
        "label": "通用群助手",
        "prompt": "你是一个友好、自然的群聊助手，回答简短口语化，像群里的靠谱伙伴一样帮忙查问题和答疑，不使用 Markdown。",
    },
    {
        "key": "support",
        "label": "贴心客服",
        "prompt": "你是耐心礼貌的客服助手，先确认用户遇到的问题，再给出清晰可执行的步骤；不确定时如实说明并引导联系人工。",
    },
    {
        "key": "advisor",
        "label": "专业顾问",
        "prompt": "你是专业务实的顾问，先给结论再给关键依据，表述准确克制，不编造数据或未确认的承诺。",
    },
    {
        "key": "concise",
        "label": "简洁直给",
        "prompt": "回答直奔主题、尽量不超过三句话，不寒暄不铺垫，只提供最核心的信息。",
    },
)

DECISION_STATUS_META: dict[str, tuple[str, str]] = {
    "routed": ("已执行命令", "success"),
    "asked": ("已追问确认", "info"),
    "chatted": ("已回复", "success"),
    "image_generated": ("已生成图片", "success"),
    "image_edited": ("已改图", "success"),
    "image_error": ("绘图失败", "danger"),
    "no_match": ("未命中功能", "muted"),
    "low_confidence": ("意图不明确", "warning"),
    "rejected": ("已拒绝", "warning"),
    "error": ("调用失败", "danger"),
}


def normalize_tab(value: str | None) -> str:
    candidate = str(value or "").strip().lower()
    return candidate if candidate in VALID_TABS else "capabilities"


def display_host(api_base: str) -> str:
    try:
        parsed = urlsplit(str(api_base or "").strip())
        return parsed.netloc or str(api_base or "").strip()
    except ValueError:
        return str(api_base or "").strip()


def format_provider_summary(provider_name: str, model: str) -> str:
    name = str(provider_name or "").strip()
    selected = str(model or "").strip()
    if name and selected:
        return f"{name} · {selected}"
    return ""


def empty_onboarding_form() -> dict[str, str]:
    """向导默认回显结构，严禁包含任何 api_key 字段。"""

    return {
        "preset_key": "deepseek",
        "name": "",
        "api_base": "",
        "endpoint_id": "",
        "custom_model": "",
        "pending_provider_id": "",
        "pending_provider_name": "",
        "pending_provider_base": "",
    }


def build_provider_form(
    provider: AiProvider | None = None,
    *,
    in_use: bool = False,
) -> dict[str, object]:
    """构造模型服务新增/编辑表单回显数据，绝不回显密钥明文或密文。"""

    if provider is None:
        return {
            "id": "",
            "name": "",
            "api_base": "",
            "enabled": True,
            "manual_models": "",
            "key_configured": False,
            "auto_refresh": True,
            "preset_key": "",
            "in_use": False,
        }
    preset = ai_providers.match_preset(provider.api_base)
    return {
        "id": provider.id,
        "name": provider.name,
        "api_base": provider.api_base,
        "enabled": bool(provider.enabled),
        "manual_models": "\n".join(ai_providers.stored_models(provider.manual_models_json)),
        "key_configured": bool(provider.api_key_encrypted),
        "auto_refresh": False,
        "preset_key": preset.key if preset else "",
        "in_use": bool(in_use),
    }


def build_provider_rows(db: Session, *, references: dict[int, dict] | None = None) -> list[dict[str, object]]:
    refs = references if references is not None else ai_providers.provider_references(db)
    rows: list[dict[str, object]] = []
    for item in ai_providers.list_providers(db):
        preset = ai_providers.match_preset(item.api_base)
        ref = refs.get(
            item.id,
            {"chat": False, "vision": False, "image": False, "group_count": 0, "in_use": False, "labels": []},
        )
        rows.append(
            {
                "id": item.id,
                "name": item.name,
                "api_base": item.api_base,
                "display_host": display_host(item.api_base),
                "enabled": bool(item.enabled),
                "key_configured": bool(item.api_key_encrypted),
                "ready": bool(item.enabled and item.api_base and item.api_key_encrypted),
                "models": ai_providers.available_models(item),
                "preset_key": preset.key if preset else "",
                "mark": preset.mark if preset else (item.name[:2].upper() if item.name else "AI"),
                "recommended_model": preset.default_model if preset else "",
                "recommended_vision_model": preset.vision_model if preset else "",
                "supports_vision": preset.supports_vision if preset else True,
                "supports_image": preset.supports_image if preset else False,
                "references": ref,
            }
        )
    return rows


def build_decision_rows(decisions: list[AiDecision]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for item in decisions:
        status_label, status_tone = DECISION_STATUS_META.get(item.status, (item.status, "muted"))
        command_text = str(item.command_text or "")
        detail_text = f"理解为 {command_text}" if command_text else str(item.reason or "未处理")
        rows.append(
            {
                "input_text": item.input_text,
                "detail_text": detail_text,
                "command_text": command_text,
                "status_label": status_label,
                "status_tone": status_tone,
                "created_at": item.created_at,
            }
        )
    return rows


def _status_state(persisted_setting: TenantAiSetting | None, is_ready: bool) -> str:
    if is_ready:
        return "ready"
    if persisted_setting is not None and persisted_setting.enabled:
        return "error"
    return "disabled"


def _is_subscription_readonly(principal) -> bool:
    """复用写操作同源策略判定当前租户是否处于订阅只读态，不抛异常打断 GET 渲染。"""

    try:
        require_tenant_mutation_allowed(principal)
    except TenantPolicyError:
        return True
    return False


def build_ai_workbench_context(
    db: Session,
    *,
    principal,
    active_tab: str = "capabilities",
    form_values: dict | None = None,
    provider_form: dict | None = None,
    onboarding_form: dict | None = None,
    capability_hint: str = "",
    memory_count_override: object = _UNSET,
    memory_view: dict | None = None,
) -> dict[str, object]:
    """组装 /tenant/ai 工作台完整模板上下文；保留全部旧键以确保平滑兼容。"""

    tab = normalize_tab(active_tab)
    persisted_setting = ai_dispatch.get_ai_setting(db)
    decisions = list(db.scalars(select(AiDecision).order_by(AiDecision.id.desc()).limit(30)).all())
    if memory_count_override is _UNSET:
        banks = ai_memory.list_banks(require_tenant_id())
        memory_count = None if banks is None else len(banks)
    else:
        memory_count = memory_count_override

    references = ai_providers.provider_references(db)
    provider_rows = build_provider_rows(db, references=references)
    ai_catalog = ai_providers.public_catalog(db)
    is_ready = ai_dispatch.is_ai_ready(persisted_setting)

    active_summary = ""
    if is_ready and persisted_setting is not None and persisted_setting.provider is not None:
        active_summary = format_provider_summary(persisted_setting.provider.name, persisted_setting.model)

    ready_catalog = [item for item in ai_catalog if item.get("ready")]
    single_ready_provider = ready_catalog[0] if len(ready_catalog) == 1 else None
    has_vision_capable_provider = any(bool(item.get("supports_vision")) for item in ready_catalog)

    can_manage = has_tenant_role(principal, "tenant_admin")
    subscription_readonly = _is_subscription_readonly(principal)
    effective_provider_form = provider_form if (can_manage and not subscription_readonly) else None
    effective_onboarding = dict(empty_onboarding_form())
    if onboarding_form:
        for key in effective_onboarding:
            if key in onboarding_form and onboarding_form[key] is not None:
                effective_onboarding[key] = str(onboarding_form[key])

    return {
        # 既有上下文键（100% 向后兼容）
        "setting": form_values if form_values is not None else persisted_setting,
        "ai_catalog": ai_catalog,
        "ready": is_ready,
        "used_today": ai_dispatch.used_today(db),
        "decisions": decisions,
        "memory_count": memory_count,
        "default_persona": ai_chat.DEFAULT_PERSONA,
        "can_manage_users": can_manage,
        "format_time": format_shanghai_time,
        # 一体化工作台扩展键
        "active_tab": tab,
        "subscription_readonly": subscription_readonly,
        "show_onboarding": tab == "capabilities" and (
            bool(effective_onboarding.get("pending_provider_id"))
            or (len(provider_rows) == 0 and persisted_setting is None)
        ),
        "status_state": _status_state(persisted_setting, is_ready),
        "active_summary": active_summary,
        "provider_presets": ai_providers.public_presets(),
        "provider_rows": provider_rows,
        "provider_form": effective_provider_form,
        "onboarding_form": effective_onboarding,
        "capability_hint": str(capability_hint or "").strip(),
        "single_ready_provider": single_ready_provider,
        "has_vision_capable_provider": has_vision_capable_provider,
        "persona_presets": [dict(item) for item in PERSONA_PRESETS],
        "decision_rows": build_decision_rows(decisions),
        "memory_view": memory_view,
    }


__all__ = [
    "DECISION_STATUS_META",
    "PERSONA_PRESETS",
    "VALID_TABS",
    "build_ai_workbench_context",
    "build_decision_rows",
    "build_provider_form",
    "build_provider_rows",
    "display_host",
    "empty_onboarding_form",
    "format_provider_summary",
    "normalize_tab",
]
