"""插件页面的配置卡片、筛选项与运行摘要，复用公共运行时服务。"""

from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import BotPlugin, Plugin
from app.services.plugin_runtime import get_plugin_runtime_meta, get_plugin_runtime_meta_map
from app.services.plugin_schemas import (
    build_plugin_config_view,
    dump_config_json,
    missing_required_config_fields,
    parse_config_json,
)
from app.services.plugin_secrets import decrypt_plugin_secret_config
from app.services.runtime import build_binding_dispatch_view, build_binding_runtime_view


def build_binding_schema_cards(bindings: list[BotPlugin]) -> list[dict[str, object]]:
    cards: list[dict[str, object]] = []
    for binding in bindings:
        plugin_code = binding.plugin.code if binding.plugin else None
        # 页面只需要知道哪些敏感字段已经配置。服务端在可信绑定范围内解密后仅传
        # 布尔状态给模板，密钥原文不会进入 HTML、JSON 预览或浏览器表单值。
        secret_config = decrypt_plugin_secret_config(
            tenant_id=int(binding.tenant_id),
            binding_id=int(binding.id),
            encrypted=binding.secret_config_encrypted,
        )
        config_data = parse_config_json(binding.config_json)
        proxy_bypass = str(config_data.pop("proxy_bypass", "") or "").strip()
        proxy_url = str(config_data.pop("proxy_url", "") or "").strip()
        direct = config_data.pop("proxy_mode", "") == "direct"
        # 历史代理账号字段不再支持，也不进入原始 JSON 预览。
        config_data.pop("proxy_username", None)
        config_data.pop("proxy_password", None)
        # 代理配置只由独立区域展示；原始 JSON 预览和应用配置不再重复暴露。
        config_view = build_plugin_config_view(
            plugin_code,
            dump_config_json(config_data),
            secret_config=secret_config,
        )
        if plugin_code == "maibot_adapter":
            config_view["management_url"] = f"/plugins/{binding.plugin_id}"
        cards.append(
            {
                "binding": binding,
                "config_view": config_view,
                "proxy_view": _proxy_view(
                    proxy_url=proxy_url,
                    direct=direct,
                    proxy_bypass=proxy_bypass,
                ),
                "has_schema": config_view["mode"] == "schema",
                "runtime_info": get_plugin_runtime_meta(plugin_code),
                "runtime_view": build_binding_runtime_view(binding),
            }
        )
    return cards


def _proxy_view(
    *,
    proxy_url: str,
    proxy_bypass: str,
    direct: bool,
) -> dict[str, object]:
    """向页面提供可编辑的代理地址和绕过列表；代理不支持账号密码。"""

    return {
        "mode": "direct" if direct else "proxy" if proxy_url else "inherit",
        "url": proxy_url,
        "bypass": proxy_bypass,
    }


def build_binding_schema_cards_with_dispatch(db: Session, bindings: list[BotPlugin]) -> list[dict[str, object]]:
    cards = build_binding_schema_cards(bindings)
    for card, binding in zip(cards, bindings):
        card["dispatch_view"] = build_binding_dispatch_view(db, binding)
    return cards


def build_plugin_runtime_summary(
    plugins: list[Plugin],
    bindings: list[BotPlugin],
    *,
    runtime_map: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, int]:
    if runtime_map is None:
        runtime_map = get_plugin_runtime_meta_map(plugin.code for plugin in plugins)
    functional_plugins = [plugin for plugin in plugins if runtime_map.get(plugin.code, {}).get("plugin_category") == "functional"]
    migrated_functional = [
        plugin for plugin in functional_plugins if runtime_map.get(plugin.code, {}).get("migration_state") == "migrated"
    ]
    executable_functional = [
        plugin for plugin in migrated_functional if runtime_map.get(plugin.code, {}).get("supports_execution")
    ]
    active_bindings = [binding for binding in bindings if binding.status == "enabled"]
    invalid_manifests = [plugin for plugin in plugins if runtime_map.get(plugin.code, {}).get("manifest_valid") is False]
    warning_manifests = [
        plugin
        for plugin in plugins
        if runtime_map.get(plugin.code, {}).get("manifest_valid") is not False
        and runtime_map.get(plugin.code, {}).get("manifest_warnings")
    ]
    return {
        "functional_total": len(functional_plugins),
        "functional_migrated": len(migrated_functional),
        "functional_executable": len(executable_functional),
        "bindings_total": len(bindings),
        "bindings_active": len(active_bindings),
        "manifest_invalid": len(invalid_manifests),
        "manifest_warning": len(warning_manifests),
    }


def plugin_matches_filters(
    plugin: Plugin,
    runtime_info: dict[str, object],
    *,
    keyword: str = "",
    plugin_type: str = "",
    category: str = "",
    migration_state: str = "",
    execution_state: str = "",
    manifest_state: str = "",
) -> bool:
    normalized_keyword = keyword.strip().lower()
    if normalized_keyword:
        haystack = " ".join(
            [
                str(plugin.code or ""),
                str(plugin.display_name or ""),
                str(plugin.description or ""),
                str(plugin.author or ""),
                str(plugin.plugin_type or ""),
                str(runtime_info.get("plugin_category") or ""),
                str(runtime_info.get("migration_state") or ""),
            ]
        ).lower()
        if normalized_keyword not in haystack:
            return False

    if plugin_type and (plugin.plugin_type or "") != plugin_type:
        return False
    if category and str(runtime_info.get("plugin_category") or "") != category:
        return False
    if migration_state and str(runtime_info.get("migration_state") or "") != migration_state:
        return False

    supports_execution = bool(runtime_info.get("supports_execution"))
    if execution_state == "executable" and not supports_execution:
        return False
    if execution_state == "non-executable" and supports_execution:
        return False

    manifest_valid = runtime_info.get("manifest_valid")
    has_warnings = bool(runtime_info.get("manifest_warnings"))
    if manifest_state == "valid" and manifest_valid is not True:
        return False
    if manifest_state == "invalid" and manifest_valid is not False:
        return False
    if manifest_state == "warning" and not (manifest_valid is not False and has_warnings):
        return False

    return True


def build_plugin_filter_options(
    plugins: list[Plugin], plugin_runtime_map: dict[str, dict[str, object]]
) -> dict[str, list[tuple[str, str]]]:
    plugin_types = sorted({(plugin.plugin_type or "").strip() for plugin in plugins if (plugin.plugin_type or "").strip()})
    categories = sorted(
        {
            str(plugin_runtime_map.get(plugin.code, {}).get("plugin_category") or "").strip()
            for plugin in plugins
            if str(plugin_runtime_map.get(plugin.code, {}).get("plugin_category") or "").strip()
        }
    )
    migration_states = sorted(
        {
            str(plugin_runtime_map.get(plugin.code, {}).get("migration_state") or "").strip()
            for plugin in plugins
            if str(plugin_runtime_map.get(plugin.code, {}).get("migration_state") or "").strip()
        }
    )
    return {
        "plugin_types": [("", "全部")] + [(item, item) for item in plugin_types],
        "categories": [("", "全部")] + [(item, item) for item in categories],
        "migration_states": [("", "全部")] + [(item, item) for item in migration_states],
        "execution_states": [("", "全部"), ("executable", "可执行"), ("non-executable", "不可执行")],
        "manifest_states": [("", "全部"), ("valid", "有效"), ("invalid", "无效"), ("warning", "警告")],
    }


def build_plugin_binding_summary(
    db: Session,
    plugins: list[Plugin],
    *,
    active_channels: list[dict[str, object]],
) -> dict[int, dict[str, object]]:
    """按插件汇总账号绑定态与必填配置缺失项，供单账号 1 步启用与多账号卡片复用。"""

    bot_ids = sorted({int(ch["bot_id"]) for ch in active_channels if ch.get("bot_id")})
    single_bot_id = bot_ids[0] if len(active_channels) == 1 and len(bot_ids) == 1 else None
    bindings_by_plugin: dict[int, list[BotPlugin]] = {}
    if bot_ids and plugins:
        plugin_ids = [int(plugin.id) for plugin in plugins]
        for binding in db.scalars(
            select(BotPlugin).where(
                BotPlugin.bot_id.in_(bot_ids),
                BotPlugin.plugin_id.in_(plugin_ids),
                BotPlugin.status != "unbound",
            )
        ).all():
            bindings_by_plugin.setdefault(int(binding.plugin_id), []).append(binding)

    total_accounts = len(active_channels)
    summary: dict[int, dict[str, object]] = {}
    for plugin in plugins:
        pid = int(plugin.id)
        rows = bindings_by_plugin.get(pid, [])
        enabled_count = sum(1 for item in rows if item.status == "enabled")
        single_binding = next((item for item in rows if single_bot_id is not None and int(item.bot_id) == single_bot_id), None)
        if single_binding is not None:
            secrets = decrypt_plugin_secret_config(
                tenant_id=int(single_binding.tenant_id),
                binding_id=int(single_binding.id),
                encrypted=single_binding.secret_config_encrypted,
            )
            missing_fields = missing_required_config_fields(plugin.code, single_binding.config_json, secret_config=secrets)
        else:
            missing_fields = missing_required_config_fields(plugin.code, None, secret_config={})
        summary[pid] = {
            "enabled_count": enabled_count,
            "bound_count": len(rows),
            "total_accounts": total_accounts,
            "single_enabled": bool(single_binding and single_binding.status == "enabled"),
            "single_binding_id": int(single_binding.id) if single_binding is not None else None,
            "missing_required_fields": missing_fields,
        }
    return summary
