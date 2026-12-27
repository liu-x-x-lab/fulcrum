"""M2-A 4 步实时新手引导与总览待办驾驶舱后端单测（零 DB 迁移）。"""

from __future__ import annotations

from sqlalchemy import select

from app.core.tenant_context import tenant_scope
from app.models.entities import (
    AiDecision,
    Bot,
    BotPlugin,
    Channel,
    Chatroom,
    Conversation,
    Message,
    Plugin,
    PluginExecutionLog,
)
from app.services.onboarding import build_onboarding_progress
from app.web import billing as billing_module
from app.web import dashboard as dashboard_module
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


def _spy(monkeypatch, module):
    captured = []
    orig = module.render

    def wrapper(request, template, **context):
        captured.append((template, context))
        return orig(request, template, **context)

    monkeypatch.setattr(module, "render", wrapper)
    return captured


def test_onboarding_progress_tracks_all_four_steps_and_permissions(provider_page_context):
    _client, ids = provider_page_context
    with tenant_scope(ids["alpha"]), ids["factory"]() as db:
        # 清空预置启用渠道，验证 0/4 起点
        for ch in db.scalars(select(Channel).where(Channel.tenant_id == ids["alpha"])).all():
            ch.is_enabled = False
        db.commit()

        p0 = build_onboarding_progress(db, ids["alpha"], can_manage_admin=True, can_operate=True)
        assert (p0["completed_count"], p0["percent"], p0["all_done"]) == (0, 0, False)
        assert p0["current_step"]["key"] == "connect_channel"

        # 权限与订阅只读态降级
        p_ro = build_onboarding_progress(
            db, ids["alpha"], can_manage_admin=False, can_operate=False, subscription_readonly=True
        )
        assert p_ro["steps"][0]["action_allowed"] is False
        assert "到期" in p_ro["steps"][0]["action_disabled_hint"]
        assert p_ro["steps"][2]["secondary_allowed"] is False

        # Step 1: 启用 1 个账号
        ch = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="主微信号", channel_type="wechat_webridge", is_enabled=True, status="online")
        db.add(ch)
        db.flush()
        p1 = build_onboarding_progress(db, ids["alpha"])
        assert (p1["completed_count"], p1["percent"]) == (1, 25)
        assert p1["current_step"]["key"] == "enable_chatroom"
        assert p1["current_step"]["action_href"] == f"/channels/{ch.id}?tab=groups"

        # Step 2: 开启 1 个正常运行群
        room = Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ch.id, external_id="r1@chatroom", name="测试群", management_status="enabled", is_active=True)
        db.add(room)
        db.flush()
        p2 = build_onboarding_progress(db, ids["alpha"])
        assert (p2["completed_count"], p2["percent"]) == (2, 50)
        assert p2["current_step"]["key"] == "enable_capability"

        # Step 3: 启用 1 个技能
        plugin = Plugin(code="m2a_skill", display_name="签到技能", description="test")
        db.add(plugin)
        db.flush()
        db.add(BotPlugin(tenant_id=ids["alpha"], bot_id=ids["bot"], plugin_id=plugin.id, status="enabled"))
        db.flush()
        p3 = build_onboarding_progress(db, ids["alpha"])
        assert (p3["completed_count"], p3["percent"]) == (3, 75)
        assert p3["current_step"]["key"] == "first_interaction"

        # Step 4: 任意一条 AI 决策 / 插件执行 / 出站消息均判定完成
        db.add(AiDecision(tenant_id=ids["alpha"], channel_id=ch.id, status="chatted", input_text="你好"))
        db.flush()
        p4 = build_onboarding_progress(db, ids["alpha"])
        assert (p4["completed_count"], p4["percent"], p4["all_done"]) == (4, 100, True)
        assert p4["current_step"] is None


def test_dashboard_context_todos_drilldown_rankings_and_chinese_accounts(provider_page_context, monkeypatch):
    client, ids = provider_page_context
    captured = _spy(monkeypatch, dashboard_module)

    with ids["factory"]() as db:
        ch = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="异常客服号", channel_type="wechat_webridge", is_enabled=True, status="offline")
        plugin = Plugin(code="m2a_rank", display_name="天气查询", description="w")
        db.add_all([ch, plugin])
        db.flush()
        room = Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ch.id, external_id="g-m2a@chatroom", name="活跃测试群", management_status="enabled", is_active=True)
        conv = Conversation(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ch.id, channel_type="wechat_webridge", external_id="g-m2a@chatroom", title="活跃测试群", chat_type="group")
        db.add_all([room, conv])
        db.flush()
        db.add(Message(tenant_id=ids["alpha"], conversation_id=conv.id, direction="in", sender_id="u1", sender_name="张三", content="天气"))
        db.add(PluginExecutionLog(tenant_id=ids["alpha"], bot_id=ids["bot"], plugin_code="m2a_rank", attempted=True, ok=True, status="ok", outbound_count=1))
        db.commit()
        ch_id, room_id, plugin_id = int(ch.id), int(room.id), int(plugin.id)

    _login(client, "admin")
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    _tpl, ctx = captured[-1]

    # 既有上下文键全部保留
    for key in ("stats", "dashboard_metrics", "trend_series", "rankings", "ops_snapshot", "bot_rows"):
        assert key in ctx
    assert ctx["tenant_id"] == ids["alpha"]
    assert ctx["subscription_readonly"] is False
    assert "onboarding" in ctx

    todo_keys = [item["key"] for item in ctx["todo_items"]]
    assert "abnormal_channels" in todo_keys and "ai_unconfigured" in todo_keys

    # 全量下钻 rankings（彻底移除 /bots 幽灵链接）
    rankings = ctx["rankings"]
    assert rankings["plugins"][0]["label"] == "天气查询"
    assert rankings["plugins"][0]["href"] == f"/plugins/{plugin_id}"
    assert rankings["bots"] == rankings["accounts"]
    assert rankings["bots"][0]["href"] == f"/channels/{ch_id}"
    assert all("/bots/" not in item["href"] for item in rankings["bots"])
    assert rankings["chatrooms"][0]["href"] == f"/channels/{ch_id}/chatrooms/{room_id}"
    assert rankings["users"][0]["href"].startswith("/contacts?q=")

    # account_rows 全中文状态徽标，绝不吐英文 active
    assert ctx["account_rows"]
    bad_row = next(row for row in ctx["account_rows"] if row["channel"].id == ch_id)
    assert bad_row["status_label"] == "异常" and bad_row["status_tone"] == "danger"
    assert bad_row["href"] == f"/channels/{ch_id}"
    assert all(row["status_label"] not in ("active", "online", "offline", "draft") for row in ctx["account_rows"])


def test_account_onboarding_page_uses_dual_sessions_and_exposes_context(provider_page_context, monkeypatch):
    client, ids = provider_page_context
    monkeypatch.setattr(billing_module, "SessionLocal", ids["factory"])
    captured = []
    orig = billing_module.templates.TemplateResponse

    def spy_template(request, name, context, *args, **kwargs):
        captured.append((name, context))
        return orig(request, name, context, *args, **kwargs)

    monkeypatch.setattr(billing_module.templates, "TemplateResponse", spy_template)

    _login(client, "admin")
    resp = client.get("/account/onboarding")
    assert resp.status_code == 200
    name, ctx = captured[-1]
    assert name == "account_onboarding.html"
    assert "subscription" in ctx
    assert "used_bot_count" in ctx and "bot_limit" in ctx
    assert ctx["onboarding"]["total_count"] == 4
    assert ctx["subscription_readonly"] is False
    assert ctx["can_manage_admin"] is True and ctx["can_operate"] is True
