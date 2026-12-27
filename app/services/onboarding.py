"""新用户 4 步实时上手进度服务；纯只读、零迁移、第 4 步使用轻量存在性探测。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models.entities import (
    AiDecision,
    Bot,
    BotPlugin,
    Channel,
    Chatroom,
    Conversation,
    Message,
    PluginExecutionLog,
)
from app.services import ai_dispatch
from app.services.channel_catalog import list_supported_channel_types


def _has_first_interaction(db: Session) -> bool:
    """用 LIMIT 1 存在性探测替代全表 COUNT(*)，保护消息/日志大表查询性能。"""

    has_outbound = (
        db.scalar(
            select(1)
            .select_from(Message)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .join(Bot, and_(Conversation.bot_id == Bot.id, Bot.deleted_at.is_(None)))
            .where(Message.direction == "out")
            .limit(1)
        )
        is not None
    )
    if has_outbound:
        return True
    if db.scalar(select(1).select_from(AiDecision).limit(1)) is not None:
        return True
    return db.scalar(select(1).select_from(PluginExecutionLog).limit(1)) is not None


def build_onboarding_progress(
    db: Session,
    tenant_id: int,
    *,
    can_manage_admin: bool = True,
    can_operate: bool = True,
    subscription_readonly: bool = False,
) -> dict[str, Any]:
    """实时计算当前租户的 4 步上手进度与角色/订阅权限降级标记。"""

    enabled_channel_ids = list(
        db.scalars(
            select(Channel.id)
            .where(
                Channel.deleted_at.is_(None),
                Channel.is_enabled.is_(True),
                Channel.channel_type.in_(list_supported_channel_types()),
            )
            .order_by(Channel.id.asc())
        ).all()
    )
    enabled_channel_count = len(enabled_channel_ids)
    first_channel_id = int(enabled_channel_ids[0]) if enabled_channel_ids else None

    enabled_group_count = int(
        db.scalar(
            select(func.count(Chatroom.id))
            .join(Channel, Channel.id == Chatroom.channel_id)
            .where(
                Channel.deleted_at.is_(None),
                Chatroom.management_status == "enabled",
                Chatroom.status != "left",
            )
        )
        or 0
    )

    ai_ready = ai_dispatch.is_ai_ready(ai_dispatch.get_ai_setting(db))
    enabled_plugin_count = int(
        db.scalar(
            select(func.count(BotPlugin.id))
            .join(Bot, Bot.id == BotPlugin.bot_id)
            .where(Bot.deleted_at.is_(None), BotPlugin.status == "enabled")
        )
        or 0
    )
    has_interaction = _has_first_interaction(db)

    admin_allowed = bool(can_manage_admin and not subscription_readonly)
    ops_allowed = bool(can_operate and not subscription_readonly)
    admin_hint = (
        "当前订阅已到期，续费后可操作"
        if subscription_readonly
        else ("" if can_manage_admin else "由企业管理员配置")
    )
    ops_hint = (
        "当前订阅已到期，续费后可操作"
        if subscription_readonly
        else ("" if can_operate else "由运营或管理员配置")
    )

    if ai_ready and enabled_plugin_count > 0:
        cap_done_label = f"AI 与 {enabled_plugin_count} 个技能已就绪"
    elif ai_ready:
        cap_done_label = "AI 助手已就绪"
    elif enabled_plugin_count > 0:
        cap_done_label = f"已启用 {enabled_plugin_count} 个技能"
    else:
        cap_done_label = ""

    raw_steps: list[dict[str, Any]] = [
        {
            "index": 1,
            "key": "connect_channel",
            "title": "接入第一个账号",
            "description": "连接个人微信、企业微信或 Telegram",
            "done": enabled_channel_count >= 1,
            "done_label": f"已接入 {enabled_channel_count} 个账号" if enabled_channel_count >= 1 else "",
            "action_label": "去接入账号",
            "action_href": "/channels/connect",
            "action_allowed": admin_allowed,
            "action_disabled_hint": admin_hint,
            "secondary_label": "",
            "secondary_href": "",
            "secondary_allowed": False,
        },
        {
            "index": 2,
            "key": "enable_chatroom",
            "title": "开启 1 个正常运行群",
            "description": "让机器人开始在目标群聊内响应消息",
            "done": enabled_group_count >= 1,
            "done_label": f"已开启 {enabled_group_count} 个群" if enabled_group_count >= 1 else "",
            "action_label": "去开启群聊",
            "action_href": f"/channels/{first_channel_id}?tab=groups" if first_channel_id else "/chatrooms",
            "action_allowed": ops_allowed,
            "action_disabled_hint": ops_hint,
            "secondary_label": "",
            "secondary_href": "",
            "secondary_allowed": False,
        },
        {
            "index": 3,
            "key": "enable_capability",
            "title": "启用 AI 助手或 1 个技能",
            "description": "配置智能对话或按需开启实用群技能",
            "done": bool(ai_ready or enabled_plugin_count >= 1),
            "done_label": cap_done_label,
            "action_label": "60 秒接入 AI",
            "action_href": "/tenant/ai",
            "action_allowed": admin_allowed,
            "action_disabled_hint": admin_hint,
            "secondary_label": "逛插件市场",
            "secondary_href": "/plugins",
            "secondary_allowed": ops_allowed,
        },
        {
            "index": 4,
            "key": "first_interaction",
            "title": "群里 @ 机器人验证效果",
            "description": "发送一条测试提问，确认机器人正常回复",
            "done": has_interaction,
            "done_label": "已完成首次互动" if has_interaction else "",
            "action_label": "查看消息中心",
            "action_href": "/messages",
            "action_allowed": True,
            "action_disabled_hint": "",
            "secondary_label": "",
            "secondary_href": "",
            "secondary_allowed": False,
        },
    ]

    current_step: dict[str, Any] | None = None
    completed_count = 0
    for step in raw_steps:
        if step["done"]:
            completed_count += 1
            step["is_current"] = False
        elif current_step is None:
            step["is_current"] = True
            current_step = step
        else:
            step["is_current"] = False

    return {
        "tenant_id": int(tenant_id),
        "completed_count": completed_count,
        "total_count": 4,
        "all_done": completed_count == 4,
        "percent": completed_count * 25,
        "current_step": current_step,
        "steps": raw_steps,
    }


__all__ = ["build_onboarding_progress"]
