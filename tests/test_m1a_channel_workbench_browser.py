"""M1-A 账号单页工作台、孤儿 Bot 折叠区与 3 平台接入向导浏览器回归。"""

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

expect = pytest.importorskip("playwright.sync_api").expect

from test_select_layout import browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _make_env():
    env = Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())
    env.filters["channel_type_label"] = lambda value: {
        "wechat_webridge": "手机微桥",
        "wechat_ipad": "微信扫码",
        "wechat_winauto": "Windows 微信",
        "wechat_gugatool": "咕嘎助手",
        "workwechat": "企业微信",
        "telegram": "Telegram",
    }.get(value, str(value))
    env.filters["bj_time"] = lambda value: str(value) if value else "-"
    return env


def _base_context(path="/channels/1", title="账号工作台"):
    return {
        "request": SimpleNamespace(url=SimpleNamespace(path=path, query=""), state=SimpleNamespace(project_info=None)),
        "page_title": title,
        "page_title_class": "",
        "nav_items": [{"label": "账号", "href": "/channels", "active": True}],
        "section_nav_items": [],
        "current_user": SimpleNamespace(display_name="管理员", role="tenant_admin"),
        "csrf_token": "test-csrf",
        "format_time": lambda value: str(value),
        "notice": "",
        "notice_tone": "",
        "quota": {"remaining": 3},
        "quota_error": "",
    }


def _open_page(browser, html, path="/channels/1", color_scheme="light", extra_routes=None):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce", color_scheme=color_scheme)

    def serve(route):
        url = urlsplit(route.request.url)
        if url.path.startswith("/static/"):
            asset = ROOT / "app" / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=str(asset))
                return
        if extra_routes and url.path in extra_routes:
            extra_routes[url.path](route)
            return
        if url.path == path:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body="<html><body>ok</body></html>")

    context.route("http://fulcrum.test/**", serve)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"http://fulcrum.test{path}")
    return context, page, errors


def _channel_stub(channel_type="wechat_webridge", is_enabled=True):
    return SimpleNamespace(
        id=1,
        bot_id=10,
        name="售后一号",
        channel_type=channel_type,
        is_enabled=is_enabled,
        api_base="",
        dm_policy="allowlist",
        allow_from="",
        provider_node=None,
        provider_account=None,
    )


def _account_stub(name="售后一号"):
    return {"name": name, "secondary": "", "avatar_url": "", "initials": "售"}


def _assert_no_overflow(page, label=""):
    for width, height in ((1440, 900), (1024, 768), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (label, width)


def test_channel_detail_overview_webridge_warning_chips_and_modal(browser):
    env = _make_env()
    live = {
        "online": True,
        "battery_percent": 86,
        "battery_state": "充电中",
        "memory_used_percent": 54,
        "pending": 3,
        "running": 1,
        "lag_p90": 42,
        "lag_warn": True,
        "last_seen_at": "2026-12-27 14:05:12",
    }
    device = {
        "registered_at": "2026-12-01 10:00:00",
        "hardware": [{"label": "机型", "value": "iPhone 15"}],
        "basic": [],
        "fields": [{"label": "登录态", "value": "正常"}],
        "lag": {"chart": {"items": []}, "recent_count": 0, "recent_p90": None, "recent_max": None},
        "pending_chart": {"items": [], "max_value": 0},
        "battery_chart": {"items": []},
        "memory_chart": {"items": []},
        "cache_chart": {"items": []},
        "event_chart": {"items": []},
        "extra": [],
        "capabilities": ["messages", "groups"],
        "capability_count": 2,
    }
    ctx = _base_context("/channels/1")
    ctx.update({
        "channel": _channel_stub("wechat_webridge", True),
        "account": _account_stub(),
        "binding": SimpleNamespace(status="active"),
        "connection": {"state": "active", "label": "已连接"},
        "presence": {"state": "online", "label": "刚刚活跃"},
        "channel_definition": SimpleNamespace(label="手机微桥"),
        "channel_config_field_map": {},
        "can_manage_channel": True,
        "active_tab": "overview",
        "tab_counts": {"skills_enabled": 1, "skills_total": 2, "groups": 4, "contacts": 12},
        "webridge_live": live,
        "webridge_device": device,
        "pending_group_invitations": 2,
        "message_total": 99,
        "primary_hero_action": {"kind": "sync_groups", "label": "同步群聊", "action": "/channels/1/wechat-webridge/command", "command_name": "groups_all"},
    })
    html = env.get_template("channel_detail.html").render(**ctx)
    assert "机器人" not in html.split("<nav class=\"chatroom-tabs")[0] or "机器人额度" not in html.split("edit-channel-modal")[0]
    context, page, errors = _open_page(browser, html, "/channels/1", color_scheme="dark")
    try:
        assert page.locator(".chatroom-tabs a").count() == 4
        # 告警语义色修复：pending>0 与 lag_warn=True 必须用 chip badge-warning
        expect(page.locator('[data-live="backlog"]')).to_have_class("chip badge-warning")
        expect(page.locator('[data-live="lag"]')).to_have_class("chip badge-warning")
        # 折叠设备详情默认关闭，点击展开
        details = page.locator("details.ch-device-disclosure")
        expect(details).not_to_have_attribute("open", "")
        details.locator("> summary").click()
        expect(details).to_have_attribute("open", "")
        # 启用态弹窗内删除按钮置灰并附前置提示
        page.get_by_role("button", name="账号设置").click()
        expect(page.locator("#edit-channel-modal")).to_be_visible()
        assert "需先停用账号后才可删除" in page.locator(".ch-danger-zone").inner_text()
        assert page.locator(".ch-danger-zone button").is_disabled()
        page.locator('#edit-channel-modal [data-modal-close]').first.click()
        _assert_no_overflow(page, "channel-overview-dark")
        assert not errors
    finally:
        context.close()


def test_channel_detail_skills_toggle_groups_contacts_and_readonly(browser):
    env = _make_env()
    skills = [
        {"plugin_id": 5, "code": "weather", "name": "天气查询", "description": "查城市天气",
         "binding_id": 12, "enabled": True, "group_default_enabled": False, "enabled_group_count": 2,
         "scope_summary": "仅指定群（2 个群已开）", "missing_required_fields": [],
         "toggle_url": "/plugins/toggle-direct", "config_url": "/plugins/5"},
        {"plugin_id": 6, "code": "search", "name": "联网搜索", "description": "需配置 API Key",
         "binding_id": None, "enabled": False, "group_default_enabled": False, "enabled_group_count": 0,
         "scope_summary": "", "missing_required_fields": ["接口密钥"],
         "toggle_url": "/plugins/toggle-direct", "config_url": "/plugins/6"},
    ]
    base_kwargs = {
        "channel": _channel_stub("wechat_webridge", True),
        "account": _account_stub(),
        "binding": SimpleNamespace(status="active"),
        "connection": {"state": "active", "label": "已连接"},
        "presence": {"state": "online", "label": "刚刚活跃"},
        "channel_definition": SimpleNamespace(label="手机微桥"),
        "channel_config_field_map": {},
        "can_manage_channel": True,
        "tab_counts": {"skills_enabled": 1, "skills_total": 2, "groups": 1, "contacts": 1},
        "channel_skills": skills,
    }
    ctx = _base_context("/channels/1")
    ctx.update({**base_kwargs, "active_tab": "skills"})
    html = env.get_template("channel_detail.html").render(**ctx)

    def mock_toggle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body='{"ok": true, "is_enabled": false, "needs_config": true, "config_url": "/plugins/6", "notice": "已绑定，还差必填配置（接口密钥）"}',
        )

    context, page, errors = _open_page(browser, html, "/channels/1", extra_routes={"/plugins/toggle-direct": mock_toggle})
    try:
        assert page.locator(".ch-skill-row").count() == 2
        assert page.locator("[data-ch-skill-missing]").nth(1).is_visible()
        # 点击未补配置技能开关，后端返回 needs_config 后回滚为关闭态
        toggles = page.locator("[data-ch-skill-toggle]")
        toggles.nth(1).click(force=True)
        expect(toggles.nth(1)).not_to_be_checked()
        _assert_no_overflow(page, "channel-skills")
        assert not errors
    finally:
        context.close()

    # 只读态禁用技能开关且不渲染账号设置按钮
    ro_ctx = _base_context("/channels/1")
    ro_ctx.update({**base_kwargs, "active_tab": "skills", "can_manage_channel": False})
    ro_html = env.get_template("channel_detail.html").render(**ro_ctx)
    rctx, rpage, rerrors = _open_page(browser, ro_html, "/channels/1")
    try:
        assert rpage.get_by_role("button", name="账号设置").count() == 0
        assert rpage.locator("[data-ch-skill-toggle]").first.is_disabled()
        assert not rerrors
    finally:
        rctx.close()

    # 群聊 / 好友轻量摘要 Tab（消费扁平键 group_preview_rows / contact_preview_rows + 真实模式枚举）零溢出
    for tab, extra in (
        ("groups", {
            "group_preview_rows": [{"id": 9, "identity": {"name": "VIP群", "secondary": "", "avatar_url": "", "initials": "V"}, "member_count": 32, "management_status": "disabled", "management_label": "只采集消息", "is_left": False}],
            "group_full_url": "/chatrooms?channel_id=1",
        }),
        ("contacts", {
            "contact_preview_rows": [{"identity": {"name": "张三", "secondary": "", "avatar_url": "", "initials": "张"}, "remark": "客户A", "group_count": 2, "conversation_id": 5}],
            "contact_full_url": "/contacts?channel_id=1",
        }),
    ):
        tctx = _base_context("/channels/1")
        tctx.update({**base_kwargs, "active_tab": tab, **extra})
        thtml = env.get_template("channel_detail.html").render(**tctx)
        tc, tp, te = _open_page(browser, thtml, "/channels/1")
        try:
            if tab == "groups":
                assert "VIP群" in tp.content()
                opts = tp.locator("[data-ch-group-mode] option").evaluate_all("els => els.map(e => e.value)")
                assert opts == ["enabled", "disabled", "archived"]
            else:
                assert "张三" in tp.content()
            _assert_no_overflow(tp, f"channel-{tab}")
            assert not te
        finally:
            tc.close()


def test_channels_orphan_bots_collapsed_and_hidden_when_empty(browser):
    env = _make_env()
    ctx = _base_context("/channels", "账号接入")
    ctx.update({
        "account_rows": [
            {"channel": _channel_stub("wechat_webridge", True), "identity": _account_stub(),
             "connection": {"state": "active", "label": "已连接"},
             "presence": {"state": "online", "label": "刚刚活跃"},
             "binding": SimpleNamespace(status="active")},
        ],
        "can_manage_channel": True,
        "orphan_bots": [],
    })
    empty_html = env.get_template("channels.html").render(**ctx)
    assert "ch-orphan-box" not in empty_html

    ctx["orphan_bots"] = [{"id": 42, "name": "旧测试记录", "binding_count": 1, "occupies_quota": True, "release_url": "/bots/42/release-orphan"}]
    html = env.get_template("channels.html").render(**ctx)
    context, page, errors = _open_page(browser, html, "/channels")
    try:
        # 启用态删除按钮置灰可见
        assert page.locator(".account-record-row button[disabled]").count() == 1
        orphan = page.locator("details.ch-orphan-box")
        expect(orphan).not_to_have_attribute("open", "")
        orphan.locator("summary").click()
        expect(orphan).to_have_attribute("open", "")
        assert "释放额度" in orphan.inner_text()
        _assert_no_overflow(page, "channels-orphan")
        assert not errors
    finally:
        context.close()


def test_channel_connect_three_platforms_2x2_methods_and_done_card(browser):
    env = _make_env()
    # Step 1: 严格 3 平台且无协议黑话
    ctx1 = _base_context("/channels/connect", "接入账号")
    ctx1.update({"stage": "choose", "connection": {"state": "draft", "label": "待接入"}})
    html1 = env.get_template("channel_connect.html").render(**ctx1)
    for forbidden in ("微桥 WeBridge", "咕嘎助手", "iPad 协议", "Windows 客户端"):
        assert forbidden not in html1
    c1, p1, e1 = _open_page(browser, html1, "/channels/connect")
    try:
        assert p1.locator(".connect-platform-card").count() == 3
        _assert_no_overflow(p1, "connect-choose")
        assert not e1
    finally:
        c1.close()

    # Step 2: 个人微信 2x2 方式网格
    ctx2 = _base_context("/channels/connect", "接入账号")
    ctx2.update({"stage": "wechat_method", "connection": {"state": "draft", "label": "待接入"}})
    html2 = env.get_template("channel_connect.html").render(**ctx2)
    c2, p2, e2 = _open_page(browser, html2, "/channels/connect", color_scheme="dark")
    try:
        assert p2.locator(".connect-method-card").count() == 4
        assert p2.locator(".connect-method-card.is-recommended").count() == 1
        _assert_no_overflow(p2, "connect-wechat-method-dark")
        assert not e2
    finally:
        c2.close()

    # Step 2 configure (iPad): 代理网络默认折叠
    ctx_ipad = _base_context("/channels/connect", "接入账号")
    ctx_ipad.update({
        "stage": "configure",
        "requested_type": "wechat_ipad",
        "is_relogin": False,
        "channel": None,
        "provider_nodes": [],
        "proxy_regions": [],
        "local_connectors": [],
        "connection": {"state": "draft", "label": "待接入"},
    })
    html_ipad = env.get_template("channel_connect.html").render(**ctx_ipad)
    ci, pi, ei = _open_page(browser, html_ipad, "/channels/connect")
    try:
        adv = pi.locator("details.connect-advanced-box")
        expect(adv).not_to_have_attribute("open", "")
        adv.locator("summary").click()
        expect(adv).to_have_attribute("open", "")
        assert pi.locator('input[name="proxy_mode"]').count() == 4
        _assert_no_overflow(pi, "connect-ipad-configure")
        assert not ei
    finally:
        ci.close()

    # Step 3 done: 冷启动引导卡（微桥同步复用 /wechat-webridge/command + command_name=groups_all）
    ctx3 = _base_context("/channels/connect", "接入完成")
    ctx3.update({
        "stage": "done",
        "channel": _channel_stub("wechat_webridge", True),
        "account": _account_stub(),
        "sync_groups_action": "/channels/1/wechat-webridge/command",
        "connection": {"state": "active", "label": "已连接"},
    })
    html3 = env.get_template("channel_connect.html").render(**ctx3)
    c3, p3, e3 = _open_page(browser, html3, "/channels/connect")
    try:
        assert "账号已上线" in p3.locator(".connect-success-card").inner_text()
        assert p3.locator('form[action="/channels/1/wechat-webridge/command"] input[name="command_name"]').input_value() == "groups_all"
        assert p3.locator('form[action="/channels/1/wechat-webridge/command"] input[name="args_json"]').input_value() == "{}"
        assert p3.get_by_role("link", name="60 秒接入 AI 助手").get_attribute("href") == "/tenant/ai"
        _assert_no_overflow(p3, "connect-done")
        assert not e3
    finally:
        c3.close()
