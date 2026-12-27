"""群详情「机器人能力」的三层前提诊断构建器；全部正常时严格返回空列表。"""

from __future__ import annotations

from typing import Any

from app.models.entities import Channel, Chatroom
from app.services.chatroom_registry import MANAGEMENT_STATUS_LABELS


def management_status_label(chatroom: Chatroom) -> str:
    if chatroom.status == "left":
        return "已退出"
    return MANAGEMENT_STATUS_LABELS.get(chatroom.management_status or "discovered", "待启用")


def build_chatroom_diagnostics(
    channel: Channel,
    chatroom: Chatroom,
    *,
    ai_ready: bool = False,
    ai_chat_enabled: bool = False,
    bindings: list[dict[str, Any]] | None = None,
    presence_state: str = "",
    can_edit: bool = False,
) -> list[dict[str, Any]]:
    """按「账号层 → 群运行模式层 → 能力/插件总开关层」检测阻断项，正常时返回 []。"""

    items: list[dict[str, Any]] = []

    if not channel.is_enabled or presence_state == "offline":
        items.append(
            {
                "code": "channel_inactive",
                "level": "warning",
                "message": "当前账号已停用或离线，能力暂不触发",
                "fix_kind": "link",
                "fix_label": "前往账号工作台",
                "fix_url": f"/channels/{channel.id}",
            }
        )

    if chatroom.status != "left" and (chatroom.management_status or "discovered") != "enabled":
        label = management_status_label(chatroom)
        items.append(
            {
                "code": "group_not_running",
                "level": "warning",
                "message": f"本群当前为「{label}」，机器人不会回复",
                "fix_kind": "post" if can_edit else "",
                "fix_label": "一键开启正常运行",
                "fix_url": f"/channels/{channel.id}/chatrooms/{chatroom.id}/management",
                "fix_payload": {"management_status": "enabled"},
            }
        )

    for binding in bindings or []:
        if not bool(binding.get("group_scope_enabled")):
            continue
        if str(binding.get("binding_status") or "") == "enabled":
            continue
        binding_id = binding.get("binding_id")
        plugin_name = str(binding.get("plugin_name") or binding.get("plugin_code") or "技能")
        items.append(
            {
                "code": "binding_disabled",
                "level": "warning",
                "binding_id": binding_id,
                "plugin_name": plugin_name,
                "message": f"「{plugin_name}」在账号级处于停用状态",
                "fix_kind": "post" if (can_edit and binding_id) else "",
                "fix_label": "一键启用该技能",
                "fix_url": f"/plugins/{binding_id}/toggle" if binding_id else "",
                "fix_payload": {"enabled": "true"},
            }
        )

    if ai_chat_enabled and not ai_ready:
        items.append(
            {
                "code": "ai_not_ready",
                "level": "warning",
                "message": "租户 AI 助手尚未就绪",
                "fix_kind": "link",
                "fix_label": "去配置 AI 助手",
                "fix_url": "/tenant/ai",
            }
        )

    return items


__all__ = ["build_chatroom_diagnostics", "management_status_label"]
