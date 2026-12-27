"""渠道账号列表与统一四 Tab 工作台详情页；旧微桥/iPad 后台入口平滑 303 重定向。"""

from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.tenant_context import require_tenant_id
from app.models.entities import Bot, BotPlugin, Channel, Chatroom, Conversation, GroupPluginScope, Message
from app.models.saas import BotBinding
from app.services.account_identity import account_identity
from app.services.account_presence import build_account_presence
from app.services.bot_entitlements import BotEntitlementError, get_bot_quota
from app.services.crud import get_channel
from app.services.directory_pages import build_chatroom_directory, build_contact_directory
from app.services.friend_directory import friend_rows
from app.services.plugin_governance import tenant_visible_plugins
from app.services.plugin_schemas import missing_required_config_fields
from app.services.plugin_secrets import decrypt_plugin_secret_config
from app.services.provider_nodes import list_provider_nodes
from app.services.saas_auth import has_tenant_role
from app.services.tenant_admin import TenantPolicyError, require_tenant_mutation_allowed
from app.services.wechat_ipad import build_wechat_ipad_overview
from app.services.wechat_webridge import (
    friend_requests as webridge_friend_requests,
    group_invitations as webridge_group_invitations,
)
from app.services.wechat_webridge.dashboard import (
    build_webridge_device_panel,
    build_webridge_live_summary,
)
from app.services.wechat_webridge.service import reap_stale_commands
from app.services.wechat_winauto_chatrooms import build_wechat_winauto_chatroom_list
from app.services.workwechat_chatrooms import build_workwechat_chatroom_list
from app.services.workwechat_cloud_poll import load_cloud_poll_config
from app.services.workwechat_contacts import build_workwechat_contact_summary
from app.web.channels.connections import (
    _account_connection_error_message,
    _channel_connection_state,
)
from app.web.channels.definitions import BUILTIN_CHANNEL_TYPES, CHANNEL_TYPE_FORM_SCHEMA_BY_CODE
from app.web.channels.views import build_channel_chatroom_summary, build_channel_health_timeline
from app.web.shared.access import enforce_role, get_session, require_user
from app.web.shared.presentation import render
from app.web.shared.queries import build_bot_name_map


router = APIRouter()

VALID_ACCOUNT_TABS = ("overview", "skills", "groups", "contacts")
PREVIEW_LIMIT = 12


def _is_subscription_readonly(principal) -> bool:
    """复用写操作同源策略判定当前租户是否处于订阅只读态，不抛异常打断 GET 渲染。"""

    try:
        require_tenant_mutation_allowed(principal)
    except TenantPolicyError:
        return True
    return False


def _normalize_account_tab(raw_tab: str) -> str:
    candidate = str(raw_tab or "").strip().lower()
    return candidate if candidate in VALID_ACCOUNT_TABS else "overview"


def _mapped_legacy_tab(raw_tab: str) -> str:
    candidate = str(raw_tab or "").strip().lower()
    if candidate in {"groups", "contacts"}:
        return candidate
    return "overview"


def _build_primary_hero_action(
    channel: Channel,
    connection: dict[str, object],
    wechat_ipad_overview: dict[str, object] | None,
    *,
    can_manage_channel: bool,
) -> dict[str, str]:
    """为账号工作台页头收敛唯一主操作，避免多按钮并排抢视觉焦点。"""

    if channel.channel_type == "wechat_webridge":
        if connection.get("state") in {"draft", "connecting", "verified"} and can_manage_channel:
            return {
                "kind": "connect_url",
                "label": "继续接入",
                "href": f"/channels/connect?channel_id={channel.id}",
                "action": "",
                "command_name": "",
            }
        if channel.is_enabled:
            return {
                "kind": "sync_groups",
                "label": "同步群聊",
                "href": "",
                "action": f"/channels/{channel.id}/wechat-webridge/command",
                "command_name": "groups_all",
            }
        return {}
    if channel.channel_type == "wechat_ipad":
        if wechat_ipad_overview and not wechat_ipad_overview.get("is_logged_in"):
            return {
                "kind": "relogin",
                "label": "重新扫码登录",
                "href": f"/channels/{channel.id}/wechat-ipad/login-session",
                "action": "",
                "command_name": "",
            }
        return {
            "kind": "sync_groups",
            "label": "同步群聊",
            "href": "",
            "action": f"/channels/{channel.id}/wechat-ipad/sync-chatrooms",
            "command_name": "",
        }
    if channel.channel_type == "workwechat":
        return {
            "kind": "sync_groups",
            "label": "同步群聊",
            "href": "",
            "action": f"/channels/{channel.id}/workwechat/sync-chatrooms",
            "command_name": "",
        }
    if channel.channel_type == "wechat_winauto":
        return {
            "kind": "sync_groups",
            "label": "同步群聊",
            "href": "",
            "action": f"/channels/{channel.id}/wechat-winauto/sync-chatrooms",
            "command_name": "",
        }
    return {}


def _build_channel_skills(db, channel: Channel, visible_plugins: list) -> list[dict[str, object]]:
    bindings_by_plugin = {
        int(binding.plugin_id): binding
        for binding in db.scalars(
            select(BotPlugin).where(BotPlugin.bot_id == channel.bot_id, BotPlugin.status != "unbound")
        ).all()
    }
    enabled_group_counts: dict[int, int] = {}
    if bindings_by_plugin:
        for binding_id, count in db.execute(
            select(GroupPluginScope.bot_plugin_id, func.count(GroupPluginScope.id))
            .join(Chatroom, Chatroom.id == GroupPluginScope.chatroom_id)
            .where(
                GroupPluginScope.bot_plugin_id.in_([int(b.id) for b in bindings_by_plugin.values()]),
                GroupPluginScope.enabled.is_(True),
                Chatroom.channel_id == channel.id,
                Chatroom.status != "left",
            )
            .group_by(GroupPluginScope.bot_plugin_id)
        ).all():
            enabled_group_counts[int(binding_id)] = int(count or 0)

    skills: list[dict[str, object]] = []
    for plugin in visible_plugins:
        binding = bindings_by_plugin.get(int(plugin.id))
        if binding is not None:
            secrets = decrypt_plugin_secret_config(
                tenant_id=int(binding.tenant_id),
                binding_id=int(binding.id),
                encrypted=binding.secret_config_encrypted,
            )
            missing_fields = missing_required_config_fields(plugin.code, binding.config_json, secret_config=secrets)
            enabled = binding.status == "enabled"
            group_default = bool(binding.group_default_enabled)
            enabled_count = enabled_group_counts.get(int(binding.id), 0)
            if group_default:
                scope_summary = "全部运行中的群"
            elif enabled_count > 0:
                scope_summary = f"仅指定群（{enabled_count} 个群已开）"
            else:
                scope_summary = "尚未开启群"
            binding_id: int | None = int(binding.id)
        else:
            missing_fields = missing_required_config_fields(plugin.code, None, secret_config={})
            enabled = False
            group_default = False
            enabled_count = 0
            scope_summary = "未启用"
            binding_id = None
        skills.append(
            {
                "plugin_id": int(plugin.id),
                "code": plugin.code,
                "name": plugin.display_name or plugin.code,
                "description": plugin.description or "",
                "binding_id": binding_id,
                "enabled": enabled,
                "group_default_enabled": group_default,
                "enabled_group_count": enabled_count,
                "scope_summary": scope_summary,
                "missing_required_fields": missing_fields,
                "toggle_url": "/plugins/toggle-direct",
                "config_url": f"/plugins/{plugin.id}",
            }
        )
    return skills


@router.get("/channels/{channel_id}/wechat-ipad")
def ipad_account_dashboard(
    request: Request,
    channel_id: int,
    tab: str = "contacts",
    keyword: str = "",
    page: int = 1,
    conversation_id: int = 0,
    sender: str = "",
):
    """iPad 旧后台页已收敛至账号工作台，保留 303 重定向兼容。"""

    user = enforce_role(request, "readonly")
    with get_session() as db:
        channel = get_channel(db, channel_id)
        if not channel or channel.channel_type != "wechat_ipad" or channel.tenant_id != user.tenant_id:
            raise HTTPException(status_code=404, detail="Channel not found")
    params: dict[str, str] = {"tab": _mapped_legacy_tab(tab)}
    for key in ("notice", "tone"):
        value = request.query_params.get(key, "").strip()
        if value:
            params[key] = value
    return RedirectResponse(f"/channels/{channel_id}?{urlencode(params, quote_via=quote)}", status_code=303)


@router.get("/channels", response_class=HTMLResponse)
async def channels_page(request: Request, bot_id: int = 0):
    db = get_session()
    try:
        user = require_user(request)
        tenant_id = require_tenant_id()
        bot_id_filter = bot_id if bot_id > 0 else 0
        # “账号接入”列表仍以真实 Channel 为运行对象，但默认只展示业务状态，
        # 不再把 API Base、Webhook、适配 JSON 和执行端主键平铺给租户。
        channels = db.scalars(
            select(Channel)
            .where(Channel.channel_type.in_(BUILTIN_CHANNEL_TYPES), Channel.deleted_at.is_(None))
            .options(selectinload(Channel.provider_node), selectinload(Channel.provider_account))
            .order_by(Channel.id.desc())
        ).all()
        bots = db.scalars(select(Bot).where(Bot.deleted_at.is_(None)).order_by(Bot.id.desc())).all()
        bot_name_map = build_bot_name_map(bots)
        bindings = db.scalars(
            select(BotBinding)
            .where(BotBinding.tenant_id == tenant_id)
            .order_by(BotBinding.id.desc())
        ).all()
        binding_by_channel_id = {
            int(binding.channel_id): binding
            for binding in bindings
            if binding.channel_id is not None
        }
        quota_bot_ids = {
            int(binding.bot_id)
            for binding in bindings
            if binding.bot_id is not None and binding.status in {"active", "disabled"}
        }
        channel_count_by_bot: dict[int, int] = {}
        for bid, count in db.execute(
            select(Channel.bot_id, func.count(Channel.id))
            .where(Channel.deleted_at.is_(None))
            .group_by(Channel.bot_id)
        ).all():
            if bid is not None:
                channel_count_by_bot[int(bid)] = int(count or 0)
        plugin_binding_counts: dict[int, int] = {}
        for bid, count in db.execute(
            select(BotPlugin.bot_id, func.count(BotPlugin.id))
            .where(BotPlugin.status != "unbound")
            .group_by(BotPlugin.bot_id)
        ).all():
            if bid is not None:
                plugin_binding_counts[int(bid)] = int(count or 0)

        orphan_bots = [
            {
                "id": int(bot.id),
                "name": bot.name,
                "binding_count": plugin_binding_counts.get(int(bot.id), 0),
                "occupies_quota": int(bot.id) in quota_bot_ids,
                "release_url": f"/bots/{bot.id}/release-orphan",
            }
            for bot in bots
            if channel_count_by_bot.get(int(bot.id), 0) == 0
        ]

        account_rows = [
            {
                "channel": channel,
                "bot_name": bot_name_map.get(channel.bot_id, "机器人"),
                "binding": binding_by_channel_id.get(channel.id),
                "connection": _channel_connection_state(channel),
                "identity": account_identity(channel),
                "presence": build_account_presence(channel),
            }
            for channel in channels
            if not bot_id_filter or int(channel.bot_id) == bot_id_filter
        ]
        try:
            quota = get_bot_quota(db)
            quota_error = ""
        except BotEntitlementError as exc:
            quota = None
            quota_error = _account_connection_error_message(str(exc))
        return render(
            request,
            "channels.html",
            page_title="账号接入",
            account_rows=account_rows,
            orphan_bots=orphan_bots,
            bot_id_filter=bot_id_filter,
            can_manage_channel=has_tenant_role(user, "tenant_admin"),
            subscription_readonly=_is_subscription_readonly(user),
            quota=quota,
            quota_error=quota_error,
            notice=request.query_params.get("notice", ""),
        )
    finally:
        db.close()


@router.get("/channels/{channel_id}", response_class=HTMLResponse)
async def channel_detail_page(request: Request, channel_id: int, tab: str = "overview"):
    db = get_session()
    try:
        user = require_user(request)
        tenant_id = require_tenant_id()
        channel = get_channel(db, channel_id)
        if not channel or channel.channel_type not in BUILTIN_CHANNEL_TYPES:
            raise HTTPException(status_code=404, detail="Channel not found")
        active_tab = _normalize_account_tab(tab)
        bots = db.scalars(select(Bot).where(Bot.deleted_at.is_(None)).order_by(Bot.id.desc())).all()
        provider_nodes = list_provider_nodes(db)
        bot_name_map = build_bot_name_map(bots)
        binding = db.scalar(select(BotBinding).where(BotBinding.channel_id == channel.id))
        connection = _channel_connection_state(channel)
        can_manage_channel = has_tenant_role(user, "tenant_admin")
        try:
            quota = get_bot_quota(db)
            quota_error = ""
        except BotEntitlementError as exc:
            quota = None
            quota_error = _account_connection_error_message(str(exc))
        # 消息列表只在消息中心里有一份:账号详情只显示总数和入口,不再自带分页表。
        message_total = int(
            db.scalar(
                select(func.count(Message.id))
                .join(Conversation, Message.conversation_id == Conversation.id)
                .where(Conversation.channel_id == channel.id)
            )
            or 0
        )
        # workwechat 云端 WS/拉取模式由本地 provider 主动注册和领取任务，不需要主服务直连 provider 的 API Base。
        workwechat_cloud_poll_config = load_cloud_poll_config(channel) if channel.channel_type == "workwechat" else None
        workwechat_cloud_poll_enabled = bool(
            channel.channel_type == "workwechat"
            and workwechat_cloud_poll_config
            and str(workwechat_cloud_poll_config.get("workwechat_delivery_mode") or "").strip() == "cloud_poll"
        )
        health_checks = {
            "api_base": True if workwechat_cloud_poll_enabled else bool(channel.api_base),
            "api_base_not_required": workwechat_cloud_poll_enabled,
            "webhook_path": bool(channel.webhook_path),
            "webhook_not_required": workwechat_cloud_poll_enabled,
            "bot_token": bool(channel.bot_token_encrypted),
            "adapter_config": bool(channel.adapter_config_json),
        }
        channel_chatroom_summary = None
        if channel.channel_type == "wechat_winauto":
            channel_chatroom_summary = build_channel_chatroom_summary(build_wechat_winauto_chatroom_list(db, channel))
        elif channel.channel_type == "workwechat":
            channel_chatroom_summary = build_channel_chatroom_summary(build_workwechat_chatroom_list(db, channel))
        workwechat_contact_summary = build_workwechat_contact_summary(db, channel) if channel.channel_type == "workwechat" else None
        wechat_ipad_overview = build_wechat_ipad_overview(channel) if channel.channel_type == "wechat_ipad" else None

        # Tab 计数保持轻量，确保 4 个 Tab 徽标在任意视图均一致可见。
        visible_plugins = tenant_visible_plugins(db, tenant_id)
        visible_plugin_ids = {int(plugin.id) for plugin in visible_plugins}
        skills_enabled = 0
        if visible_plugin_ids:
            skills_enabled = int(
                db.scalar(
                    select(func.count(BotPlugin.id)).where(
                        BotPlugin.bot_id == channel.bot_id,
                        BotPlugin.status == "enabled",
                        BotPlugin.plugin_id.in_(visible_plugin_ids),
                    )
                )
                or 0
            )
        groups_total = int(
            db.scalar(select(func.count(Chatroom.id)).where(Chatroom.channel_id == channel.id)) or 0
        )
        friends_table = friend_rows([channel])
        contacts_total = int(db.scalar(select(func.count()).select_from(friends_table)) or 0)
        tab_counts = {
            "skills_enabled": skills_enabled,
            "skills_total": len(visible_plugins),
            "groups": groups_total,
            "contacts": contacts_total,
        }

        # 按当前 Tab 按需加载重数据，避免无关查询。
        webridge_device = None
        webridge_live = None
        pending_group_invitations = 0
        pending_friend_requests = 0
        if active_tab == "overview" and channel.channel_type == "wechat_webridge":
            reap_stale_commands(db, channel)
            webridge_device = build_webridge_device_panel(db, channel)
            webridge_live = build_webridge_live_summary(db, channel)
            pending_group_invitations = webridge_group_invitations.pending_invitation_count(
                db, channel.tenant_id, channel_id=int(channel.id)
            )
            pending_friend_requests = webridge_friend_requests.pending_count(
                db, channel.tenant_id, channel_id=int(channel.id)
            )

        primary_hero_action = _build_primary_hero_action(
            channel,
            connection,
            wechat_ipad_overview,
            can_manage_channel=can_manage_channel,
        )

        channel_skills = _build_channel_skills(db, channel, visible_plugins) if active_tab == "skills" else []

        group_preview_rows: list[dict] = []
        group_preview_total = groups_total
        group_full_url = f"/chatrooms?channel_id={channel.id}"
        if active_tab == "groups":
            group_dir = build_chatroom_directory(db, channel_id=channel.id, page=1)
            group_preview_rows = group_dir["rows"][:PREVIEW_LIMIT]
            group_preview_total = int(group_dir["paging"]["total"])

        contact_preview_rows: list[dict] = []
        contact_preview_total = contacts_total
        contact_full_url = f"/contacts?channel_id={channel.id}"
        if active_tab == "contacts":
            contact_dir = build_contact_directory(db, channel_id=channel.id, page=1)
            contact_preview_rows = contact_dir["rows"][:PREVIEW_LIMIT]
            contact_preview_total = int(contact_dir["paging"]["total"])
            if channel.channel_type == "wechat_webridge":
                pending_group_invitations = webridge_group_invitations.pending_invitation_count(
                    db, channel.tenant_id, channel_id=int(channel.id)
                )
                pending_friend_requests = webridge_friend_requests.pending_count(
                    db, channel.tenant_id, channel_id=int(channel.id)
                )
        workwechat_contacts_url = (
            f"/channels/{channel.id}/workwechat/contacts" if channel.channel_type == "workwechat" else ""
        )

        return render(
            request,
            "channel_detail.html",
            page_title=f"账号详情 · {channel.name}",
            account=account_identity(channel),
            channel=channel,
            binding=binding,
            connection=connection,
            quota=quota,
            quota_error=quota_error,
            presence=build_account_presence(channel),
            bots=bots,
            bot_name_map=bot_name_map,
            builtin_channel_types=BUILTIN_CHANNEL_TYPES,
            channel_definition=CHANNEL_TYPE_FORM_SCHEMA_BY_CODE[channel.channel_type],
            channel_config_field_map={
                item["name"]: item
                for item in CHANNEL_TYPE_FORM_SCHEMA_BY_CODE[channel.channel_type]["config_fields"]
            },
            provider_nodes=provider_nodes,
            message_total=message_total,
            token_preview=channel.bot_token_masked or "-",
            health_checks=health_checks,
            channel_health_timeline=build_channel_health_timeline(db, channel.id),
            wechat_ipad_overview=wechat_ipad_overview,
            channel_chatroom_summary=channel_chatroom_summary,
            workwechat_contact_summary=workwechat_contact_summary,
            workwechat_cloud_poll_config=workwechat_cloud_poll_config,
            can_manage_channel=can_manage_channel,
            subscription_readonly=_is_subscription_readonly(user),
            # M1-A 单页工作台四 Tab 扩展键
            active_tab=active_tab,
            tab_counts=tab_counts,
            webridge_device=webridge_device,
            webridge_live=webridge_live,
            pending_group_invitations=pending_group_invitations,
            pending_friend_requests=pending_friend_requests,
            primary_hero_action=primary_hero_action,
            channel_skills=channel_skills,
            group_preview_rows=group_preview_rows,
            group_preview_total=group_preview_total,
            group_full_url=group_full_url,
            contact_preview_rows=contact_preview_rows,
            contact_preview_total=contact_preview_total,
            contact_full_url=contact_full_url,
            workwechat_contacts_url=workwechat_contacts_url,
            notice=request.query_params.get("notice", ""),
        )
    finally:
        db.close()
