"""M1-A 账号单页工作台、旧路由 303 兼容、孤儿 Bot 清理、3 平台向导与必填配置检测单测。"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from app.models.entities import Bot, BotPlugin, Channel, Chatroom, Plugin
from app.models.saas import BotBinding
from app.services.plugin_schemas import missing_required_config_fields
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


def _loc(response):
    parsed = urlsplit(response.headers["location"])
    return parsed.path, parse_qs(parsed.query), parsed.fragment


def test_missing_required_config_fields_checks_plain_and_secret_presence(monkeypatch):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class FakeField:
        name: str
        label: str
        required: bool = False
        sensitive: bool = False
        default: object = ""

    @dataclass(frozen=True)
    class FakeSchema:
        fields: tuple

    monkeypatch.setattr(
        "app.services.plugin_schemas.get_plugin_config_schema",
        lambda code: FakeSchema(
            fields=(
                FakeField("api_key", "接口密钥", required=True, sensitive=True),
                FakeField("city", "默认城市", required=True, sensitive=False, default=""),
                FakeField("note", "备注", required=False, sensitive=False, default=""),
            )
        )
        if code == "fake_plugin"
        else None,
    )

    assert missing_required_config_fields("unknown", "{}") == []
    assert missing_required_config_fields("fake_plugin", "{}") == ["接口密钥", "默认城市"]
    assert missing_required_config_fields("fake_plugin", '{"city": "   "}', secret_config={"api_key": ""}) == [
        "接口密钥",
        "默认城市",
    ]
    assert missing_required_config_fields("fake_plugin", '{"city": "上海"}', secret_config={"api_key": "sk-ok"}) == []


def test_legacy_webridge_and_ipad_routes_redirect_303_and_keep_live_json(provider_page_context):
    client, ids = provider_page_context
    with ids["factory"]() as db:
        wb = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="WB", channel_type="wechat_webridge", is_enabled=True)
        ipad = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="IPAD", channel_type="wechat_ipad", is_enabled=True)
        db.add_all([wb, ipad])
        db.commit()
        wb_id, ipad_id = wb.id, ipad.id

    _login(client, "admin")
    r_wb_groups = client.get(f"/channels/{wb_id}/wechat-webridge?tab=groups&notice=同步中", follow_redirects=False)
    path, query, _frag = _loc(r_wb_groups)
    assert r_wb_groups.status_code == 303 and path == f"/channels/{wb_id}"
    assert query["tab"] == ["groups"] and unquote(query["notice"][0]) == "同步中"

    r_wb_default = client.get(f"/channels/{wb_id}/wechat-webridge?tab=messages", follow_redirects=False)
    path, query, _frag = _loc(r_wb_default)
    assert r_wb_default.status_code == 303 and path == f"/channels/{wb_id}" and query["tab"] == ["overview"]

    live = client.get(f"/channels/{wb_id}/wechat-webridge/live")
    assert live.status_code == 200 and live.headers["content-type"].startswith("application/json")

    r_ipad = client.get(f"/channels/{ipad_id}/wechat-ipad?tab=contacts&notice=已更新", follow_redirects=False)
    path, query, _frag = _loc(r_ipad)
    assert r_ipad.status_code == 303 and path == f"/channels/{ipad_id}"
    assert query["tab"] == ["contacts"] and unquote(query["notice"][0]) == "已更新"

    # 四个工作台 Tab 均能正常 200 渲染。
    for tab in ("overview", "skills", "groups", "contacts", "invalid_tab"):
        page = client.get(f"/channels/{wb_id}?tab={tab}")
        assert page.status_code == 200, tab

    # readonly 角色允许访问微桥旧页 303 重定向与 /live 只读 JSON（POST 命令仍严守 ops）。
    ro_csrf = _login(client, "readonly")
    ro_wb = client.get(f"/channels/{wb_id}/wechat-webridge?tab=groups", follow_redirects=False)
    assert ro_wb.status_code == 303 and _loc(ro_wb)[0] == f"/channels/{wb_id}"
    assert client.get(f"/channels/{wb_id}/wechat-webridge/live").status_code == 200
    assert client.post(
        f"/channels/{wb_id}/wechat-webridge/command",
        data={"csrf_token": ro_csrf, "command_name": "groups_all"},
    ).status_code == 403


def test_bots_redirects_and_release_orphan_guards(provider_page_context):
    client, ids = provider_page_context
    csrf = _login(client, "admin")

    with ids["factory"]() as db:
        # 1) 孤儿 Bot（0 渠道）
        orphan = Bot(tenant_id=ids["alpha"], name="孤儿机器人", is_enabled=True, status="running")
        # 2) 单渠道 Bot
        single_bot = Bot(tenant_id=ids["alpha"], name="单渠道机器人", is_enabled=True, status="running")
        # 3) 多渠道 Bot
        multi_bot = Bot(tenant_id=ids["alpha"], name="多渠道机器人", is_enabled=True, status="running")
        db.add_all([orphan, single_bot, multi_bot])
        db.flush()
        ch_single = Channel(tenant_id=ids["alpha"], bot_id=single_bot.id, name="S1", channel_type="telegram", is_enabled=True)
        ch_m1 = Channel(tenant_id=ids["alpha"], bot_id=multi_bot.id, name="M1", channel_type="telegram", is_enabled=True)
        ch_m2 = Channel(tenant_id=ids["alpha"], bot_id=multi_bot.id, name="M2", channel_type="telegram", is_enabled=True)
        db.add_all([ch_single, ch_m1, ch_m2])
        db.flush()
        quota = BotBinding(
            tenant_id=ids["alpha"],
            bot_id=orphan.id,
            channel_id=None,
            adapter_type="telegram",
            bot_account_id="orphan-acct",
            device_fingerprint_hash="a" * 64,
            status="active",
        )
        db.add(quota)
        db.commit()
        orphan_id, single_id, multi_id, ch_single_id, quota_id = (
            orphan.id,
            single_bot.id,
            multi_bot.id,
            ch_single.id,
            quota.id,
        )

    r_list = client.get("/bots?notice=hi", follow_redirects=False)
    path, query, _frag = _loc(r_list)
    assert r_list.status_code == 303 and path == "/channels" and query["notice"] == ["hi"]

    r_single = client.get(f"/bots/{single_id}", follow_redirects=False)
    assert r_single.status_code == 303 and _loc(r_single)[0] == f"/channels/{ch_single_id}"

    r_multi = client.get(f"/bots/{multi_id}", follow_redirects=False)
    path, query, _frag = _loc(r_multi)
    assert r_multi.status_code == 303 and path == "/channels" and query["bot_id"] == [str(multi_id)]

    r_orphan = client.get(f"/bots/{orphan_id}", follow_redirects=False)
    path, _query, frag = _loc(r_orphan)
    assert r_orphan.status_code == 303 and path == "/channels" and frag == "orphan-bots"

    assert client.get("/bots/999999", follow_redirects=False).status_code == 404

    # 非管理员无权清理
    op_csrf = _login(client, "operator")
    assert client.post(f"/bots/{orphan_id}/release-orphan", data={"csrf_token": op_csrf}).status_code == 403

    # 切回管理员：有关联渠道的 Bot 必须返回 409
    csrf = _login(client, "admin")
    assert client.post(f"/bots/{single_id}/release-orphan", data={"csrf_token": "bad"}).status_code == 403
    conflict = client.post(
        f"/bots/{single_id}/release-orphan",
        data={"csrf_token": csrf},
        headers={"X-Requested-With": "fetch"},
    )
    assert conflict.status_code == 409 and "仍关联账号" in conflict.json()["notice"]

    # 孤儿 Bot 正常软删并释放额度
    ok = client.post(
        f"/bots/{orphan_id}/release-orphan",
        data={"csrf_token": csrf},
        headers={"X-Requested-With": "fetch"},
    )
    assert ok.status_code == 200 and ok.json()["ok"] is True
    with ids["factory"]() as db:
        assert db.get(Bot, orphan_id).deleted_at is not None
        assert db.get(BotBinding, quota_id).status == "released"


def test_connect_completed_step3_renders_done_stage(provider_page_context, monkeypatch):
    from app.web.channels import connections

    client, ids = provider_page_context
    captured = []
    orig_render = connections.render

    def spy_render(request, template, **context):
        captured.append((template, context))
        return orig_render(request, template, **context)

    monkeypatch.setattr(connections, "render", spy_render)

    with ids["factory"]() as db:
        wb = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="已完成微桥", channel_type="wechat_webridge", is_enabled=True)
        draft = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="草稿微桥", channel_type="wechat_webridge", is_enabled=False)
        db.add_all([wb, draft])
        db.commit()
        wb_id, draft_id = wb.id, draft.id

    _login(client, "admin")
    done_page = client.get(f"/channels/connect?channel_id={wb_id}&completed=1")
    assert done_page.status_code == 200
    tpl, ctx = captured[-1]
    assert tpl == "channel_connect.html"
    assert ctx["stage"] == "done"
    assert ctx["sync_groups_action"] == f"/channels/{wb_id}/wechat-webridge/command"
    assert ctx["sync_groups_is_webridge"] is True
    assert ctx["account"]["name"] == "已完成微桥"

    # 未启用草稿不允许伪造 completed=1 完成页
    draft_page = client.get(f"/channels/connect?channel_id={draft_id}&completed=1")
    assert draft_page.status_code == 200
    assert captured[-1][1]["stage"] == "webridge"


def test_channel_workbench_skills_groups_contacts_tabs(provider_page_context):
    client, ids = provider_page_context
    with ids["factory"]() as db:
        ch = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="技能测试号", channel_type="wechat_webridge", is_enabled=True)
        plugin = Plugin(code="m1a_skill", display_name="M1A 技能", description="test")
        db.add_all([ch, plugin])
        db.flush()
        binding = BotPlugin(
            tenant_id=ids["alpha"],
            bot_id=ids["bot"],
            plugin_id=plugin.id,
            status="enabled",
            group_default_enabled=False,
        )
        room = Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ch.id, external_id="g1@chatroom", name="测试群一")
        db.add_all([binding, room])
        db.commit()
        ch_id = ch.id

    _login(client, "admin")
    skills = client.get(f"/channels/{ch_id}?tab=skills")
    assert skills.status_code == 200
    groups = client.get(f"/channels/{ch_id}?tab=groups")
    assert groups.status_code == 200
    contacts = client.get(f"/channels/{ch_id}?tab=contacts")
    assert contacts.status_code == 200
