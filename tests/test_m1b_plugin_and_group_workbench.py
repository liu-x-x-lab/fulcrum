"""M1-B 插件 1 步启用闭环、群内反向添加、批量管理首屏直出与群详情统一能力工作台单测。"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.tenant_context import tenant_scope
from app.models.entities import Bot, BotPlugin, Channel, Chatroom, GroupPluginScope, Plugin
from app.services.directory_pages import build_chatroom_plugin_directory
from app.web.plugins import routes as plugin_routes
from app.web.shared.group_diagnostics import build_chatroom_diagnostics
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


@dataclass(frozen=True)
class _FakeField:
    name: str
    label: str
    required: bool = False
    sensitive: bool = False
    default: object = ""
    field_type: str = "string"
    description: str = ""
    placeholder: str = ""
    options: tuple = ()
    group: str = ""
    minimum: object = None
    maximum: object = None
    depends_on: str = ""


@dataclass(frozen=True)
class _FakeSchema:
    plugin_code: str
    fields: tuple
    schema_version: int = 1
    title: str = "Fake"
    description: str = ""


def _seed_group_env(ids):
    with ids["factory"]() as db:
        ch = Channel(
            tenant_id=ids["alpha"],
            bot_id=ids["bot"],
            name="微桥主号",
            channel_type="wechat_webridge",
            is_enabled=True,
            status="online",
        )
        plugin_ok = Plugin(code="m1b_ok", display_name="基础技能", description="ok")
        plugin_req = Plugin(code="m1b_req", display_name="需密钥技能", description="req")
        db.add_all([ch, plugin_ok, plugin_req])
        db.flush()
        room1 = Chatroom(
            tenant_id=ids["alpha"],
            bot_id=ids["bot"],
            channel_id=ch.id,
            external_id="room1@chatroom",
            name="群一",
            management_status="enabled",
            is_active=True,
        )
        room2 = Chatroom(
            tenant_id=ids["alpha"],
            bot_id=ids["bot"],
            channel_id=ch.id,
            external_id="room2@chatroom",
            name="群二",
            management_status="enabled",
            is_active=True,
        )
        db.add_all([room1, room2])
        db.commit()
        return int(ch.id), int(room1.id), int(room2.id), int(plugin_ok.id), int(plugin_req.id)


def test_plugins_single_account_context_and_toggle_direct_needs_config(provider_page_context, monkeypatch):
    client, ids = provider_page_context
    _ch_id, _r1, _r2, ok_pid, req_pid = _seed_group_env(ids)
    # 删除 fixture 预置的渠道，使租户恰好仅剩 1 个活跃渠道进入单账号模式。
    with ids["factory"]() as db:
        for ch in db.scalars(select(Channel).where(Channel.tenant_id == ids["alpha"], Channel.name != "微桥主号")).all():
            ch.deleted_at = ch.created_at
        db.commit()

    fake_schema = _FakeSchema(
        plugin_code="m1b_req",
        fields=(_FakeField("api_key", "接口密钥", required=True, sensitive=True),),
    )
    import base64
    from app.core.settings import settings

    monkeypatch.setattr(settings, "plugin_secret_key", base64.urlsafe_b64encode(b"m" * 32).decode())
    monkeypatch.setattr(plugin_routes, "sync_plugins_from_directory", lambda db, force=False: [])
    monkeypatch.setattr(
        "app.services.plugin_schemas.get_plugin_config_schema",
        lambda code: fake_schema if code == "m1b_req" else None,
    )

    captured = []
    orig_render = plugin_routes.render

    def spy_render(request, template, **context):
        captured.append((template, context))
        return orig_render(request, template, **context)

    monkeypatch.setattr(plugin_routes, "render", spy_render)

    csrf = _login(client, "admin")
    assert client.get("/plugins").status_code == 200
    _tpl, ctx = captured[-1]
    assert ctx["single_account_mode"] is True
    assert ctx["single_account"]["name"] == "微桥主号"
    assert ctx["can_manage_plugins"] is True
    assert ctx["subscription_readonly"] is False
    assert ctx["plugin_binding_summary"][req_pid]["missing_required_fields"] == ["接口密钥"]

    # 1) 缺必填配置：创建禁用绑定并返回 needs_config=True，不报 400、不假启用。
    res_req = client.post(
        "/plugins/toggle-direct",
        data={"csrf_token": csrf, "bot_id": ids["bot"], "plugin_id": req_pid, "enabled": "true"},
    )
    assert res_req.status_code == 200
    body = res_req.json()
    assert body["ok"] is True and body["is_enabled"] is False and body["needs_config"] is True
    assert body["missing_fields"] == ["接口密钥"] and f"/plugins/{req_pid}?focus_binding=" in body["config_url"]
    with ids["factory"]() as db:
        b = db.get(BotPlugin, body["binding_id"])
        assert b.status == "disabled" and b.group_default_enabled is False

    # 2) 补齐必填密钥 + auto_enable=True 保存后自动启用。
    res_edit = client.post(
        f"/plugins/{body['binding_id']}/edit",
        data={
            "csrf_token": csrf,
            "schema__api_key": "sk-filled-ok",
            "auto_enable": "true",
        },
        headers={"X-Requested-With": "fetch"},
    )
    assert res_edit.status_code == 200 and res_edit.json()["is_enabled"] is True
    assert "自动启用" in res_edit.json()["notice"]

    # 3) 正常插件一键启用：默认 group_default_enabled=False 并返回行动链接。
    res_ok = client.post(
        "/plugins/toggle-direct",
        data={"csrf_token": csrf, "bot_id": ids["bot"], "plugin_id": ok_pid, "enabled": "true"},
    )
    assert res_ok.status_code == 200
    ok_body = res_ok.json()
    assert ok_body["is_enabled"] is True and ok_body["needs_config"] is False
    assert ok_body["action_url"] == f"/chatrooms/plugin-scopes?plugin_id={ok_pid}"
    with ids["factory"]() as db:
        assert db.get(BotPlugin, ok_body["binding_id"]).group_default_enabled is False


def test_bind_supports_multiple_bot_ids(provider_page_context):
    client, ids = provider_page_context
    _ch_id, _r1, _r2, ok_pid, _req_pid = _seed_group_env(ids)
    with ids["factory"]() as db:
        bot2 = Bot(tenant_id=ids["alpha"], name="二号机器人", is_enabled=True, status="running")
        db.add(bot2)
        db.commit()
        bot2_id = int(bot2.id)

    csrf = _login(client, "admin")
    resp = client.post(
        "/plugins/bind",
        data={
            "csrf_token": csrf,
            "plugin_id": str(ok_pid),
            "bot_ids": [str(ids["bot"]), str(bot2_id)],
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    with ids["factory"]() as db:
        bindings = list(db.scalars(select(BotPlugin).where(BotPlugin.plugin_id == ok_pid)))
        assert {int(b.bot_id) for b in bindings} == {ids["bot"], bot2_id}
        assert all(not b.group_default_enabled for b in bindings)


def test_enable_group_is_atomic_and_does_not_pollute_other_groups(provider_page_context):
    client, ids = provider_page_context
    ch_id, room1_id, room2_id, ok_pid, _req_pid = _seed_group_env(ids)
    csrf = _login(client, "admin")

    # CSRF 拒绝
    assert client.post(
        f"/channels/{ch_id}/chatrooms/{room1_id}/plugins/enable-group",
        data={"csrf_token": "bad", "plugin_id": ok_pid},
    ).status_code == 403

    resp = client.post(
        f"/channels/{ch_id}/chatrooms/{room1_id}/plugins/enable-group",
        data={"csrf_token": csrf, "plugin_id": ok_pid},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["needs_config"] is False
    assert f"tab=capabilities&focus_plugin={body['binding_id']}" in body["redirect_url"]
    with ids["factory"]() as db:
        binding = db.get(BotPlugin, body["binding_id"])
        assert binding.status == "enabled" and binding.group_default_enabled is False
        s1 = db.scalar(select(GroupPluginScope).where(GroupPluginScope.chatroom_id == room1_id, GroupPluginScope.bot_plugin_id == binding.id))
        s2 = db.scalar(select(GroupPluginScope).where(GroupPluginScope.chatroom_id == room2_id, GroupPluginScope.bot_plugin_id == binding.id))
        assert s1 is not None and s1.enabled is True and s1.scope_status == "overridden"
        assert s2 is None


def test_plugin_scopes_defaults_to_first_option_and_diagnostics_rules(provider_page_context):
    client, ids = provider_page_context
    ch_id, room1_id, _room2_id, ok_pid, _req_pid = _seed_group_env(ids)
    with tenant_scope(ids["alpha"]), ids["factory"]() as db:
        db.add(BotPlugin(tenant_id=ids["alpha"], bot_id=ids["bot"], plugin_id=ok_pid, status="enabled", group_default_enabled=False))
        db.commit()
        directory = build_chatroom_plugin_directory(db, tenant_id=ids["alpha"], plugin_id=0)
        assert directory["plugin"] is not None and directory["plugin"]["id"] == ok_pid
        assert len(directory["rows"]) == 2
        missing = build_chatroom_plugin_directory(db, tenant_id=ids["alpha"], plugin_id=99999)
        assert missing["plugin"] is None

    # 诊断条：全正常严格返回 []
    healthy_ch = SimpleNamespace(id=1, is_enabled=True)
    healthy_room = SimpleNamespace(id=2, status="active", management_status="enabled")
    assert build_chatroom_diagnostics(healthy_ch, healthy_room, ai_ready=True, ai_chat_enabled=True, bindings=[], presence_state="online", can_edit=True) == []

    # 阻断项：账号停用 + 群未运行 + 账号级技能停用 + AI 未就绪
    blocked_ch = SimpleNamespace(id=1, is_enabled=False)
    blocked_room = SimpleNamespace(id=2, status="active", management_status="disabled")
    diags = build_chatroom_diagnostics(
        blocked_ch,
        blocked_room,
        ai_ready=False,
        ai_chat_enabled=True,
        bindings=[{"binding_id": 9, "plugin_name": "天气", "group_scope_enabled": True, "binding_status": "disabled"}],
        presence_state="offline",
        can_edit=True,
    )
    assert [item["code"] for item in diags] == ["channel_inactive", "group_not_running", "binding_disabled", "ai_not_ready"]

    # management JSON 响应附带最新状态标签、group_running 和完整 diagnostics（保留 binding_disabled 不误清空）
    with ids["factory"]() as db:
        b = db.scalar(select(BotPlugin).where(BotPlugin.bot_id == ids["bot"], BotPlugin.plugin_id == ok_pid))
        b.status = "disabled"
        b.group_default_enabled = True
        db.commit()
    csrf = _login(client, "admin")
    m_res = client.post(
        f"/channels/{ch_id}/chatrooms/{room1_id}/management",
        data={"csrf_token": csrf, "management_status": "disabled"},
        headers={"X-Requested-With": "fetch"},
    )
    assert m_res.status_code == 200
    m_body = m_res.json()
    assert m_body["management_status_label"] == "只采集消息"
    assert m_body["group_running"] is False
    diag_codes = [item["code"] for item in m_body["diagnostics"]]
    assert "group_not_running" in diag_codes and "binding_disabled" in diag_codes


def test_chatroom_detail_unifies_capabilities_tab(provider_page_context, monkeypatch):
    from app.web.chatrooms import directory as dir_module

    client, ids = provider_page_context
    ch_id, room1_id, _r2, _ok_pid, _req_pid = _seed_group_env(ids)
    captured = []
    orig_render = dir_module.render

    def spy_render(request, template, **context):
        captured.append((template, context))
        return orig_render(request, template, **context)

    monkeypatch.setattr(dir_module, "render", spy_render)

    _login(client, "admin")
    for raw, expected_focus in (("", "features"), ("features", "features"), ("plugins", "plugins"), ("capabilities", "features")):
        suffix = f"?tab={raw}" if raw else ""
        resp = client.get(f"/channels/{ch_id}/chatrooms/{room1_id}{suffix}")
        assert resp.status_code == 200
        _tpl, ctx = captured[-1]
        assert ctx["active_tab"] == "capabilities"
        assert ctx["initial_focus_group"] == expected_focus
        assert "addable_plugins" in ctx and "diagnostics" in ctx
        assert "capabilities_enabled_count" in ctx and "capabilities_total_count" in ctx
