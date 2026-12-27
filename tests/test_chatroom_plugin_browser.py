"""通过真实页面验证跨页选择、表单提交及保存后的群状态。"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

from app.models.entities import Chatroom, GroupPluginScope
from test_chatroom_plugin_batch import batch_context  # noqa: F401
from test_provider_node_pages import _login, provider_page_context  # noqa: F401
from test_select_layout import browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _serve_application(route, client):
    url = urlsplit(route.request.url)
    if url.path.startswith("/static/"):
        asset = ROOT / "app" / url.path.lstrip("/")
        if asset.is_file():
            route.fulfill(path=str(asset))
            return
    response = client.request(
        route.request.method,
        url.path + ("?" + url.query if url.query else ""),
        content=route.request.post_data,
        headers={name: value for name, value in route.request.headers.items() if name in {"content-type", "x-requested-with"}},
        follow_redirects=False,
    )
    route.fulfill(status=response.status_code, body=response.content, headers={name: value for name, value in response.headers.items() if name in {"content-type", "location"}})


def test_selects_across_real_pages_and_saves_current_states(batch_context, browser):
    client, ids = batch_context
    _login(client, "operator")
    with ids["factory"]() as db:
        rooms = [Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ids["channel_id"], external_id=f"browser-{i}@chatroom", name=f"分页测试 {i:02d}", management_status="enabled", is_active=True) for i in range(32)]
        db.add_all(rooms)
        db.flush()
        room_id = rooms[0].id
        db.add(GroupPluginScope(tenant_id=ids["alpha"], channel_id=ids["channel_id"], chatroom_id=room_id, bot_plugin_id=ids["bindings"][0], enabled=False, scope_status="overridden"))
        db.commit()
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
    context.route("http://fulcrum.test/**", lambda route: _serve_application(route, client))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"http://fulcrum.test/chatrooms/plugin-scopes?plugin_id={ids['plugin']}")
        first = page.locator(f'input[data-scope-room][value="{room_id}"]')
        row = first.locator("xpath=ancestor::tr")
        assert "已禁用" in row.inner_text() and "单独设置" in row.inner_text()
        first.check()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 1 个群（本页 1 个）")
        page.get_by_role("link", name="下一页").click()
        second = page.locator("input[data-scope-room]:not(:disabled)").first
        second_id = second.input_value()
        assert second_id != str(room_id)
        expect(page.locator("[data-selection-count]")).to_have_text("已选 1 个群（本页 0 个）")
        second.check()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 2 个群（本页 1 个）")
        page.get_by_role("link", name="上一页").click()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 2 个群（本页 1 个）")
        assert first.is_checked()
        if os.environ.get("QA_SCREENSHOT_DIR"):
            directory = Path(os.environ["QA_SCREENSHOT_DIR"])
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(directory / "group-plugin-management-desktop.png"), full_page=True)
        with page.expect_navigation():
            page.get_by_role("button", name="批量启用（2 个群）", exact=True).click()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 0 个群（本页 0 个）")
        assert "已启用" in row.inner_text()
        assert not first.is_checked()
        with ids["factory"]() as db:
            from sqlalchemy import select
            scopes = db.scalars(select(GroupPluginScope).where(GroupPluginScope.chatroom_id.in_([room_id, int(second_id)]), GroupPluginScope.bot_plugin_id == ids["bindings"][0])).all()
            assert len(scopes) == 2 and all(scope.enabled for scope in scopes)
        page.set_viewport_size({"width": 390, "height": 844})
        if os.environ.get("QA_SCREENSHOT_DIR"):
            page.screenshot(path=str(directory / "group-plugin-management-mobile.png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.evaluate("Array.from(document.querySelectorAll('body *')).filter(node=>{const box=node.getBoundingClientRect();return box.right>innerWidth+1 && getComputedStyle(node).position!=='absolute'}).slice(0,16).map(node=>({tag:node.tagName,class:node.className,width:node.getBoundingClientRect().width,right:node.getBoundingClientRect().right}))")
        assert not errors
    finally:
        context.close()


def test_selects_all_matching_rooms_and_excludes_one_across_pages(batch_context, browser):
    from sqlalchemy import select

    client, ids = batch_context
    _login(client, "operator")
    with ids["factory"]() as db:
        rooms = [Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ids["channel_id"], external_id=f"all-browser-{i}@chatroom", name=f"全量测试{i:03d}", management_status="enabled", is_active=True) for i in range(353)]
        db.add_all(rooms)
        db.add(Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ids["channel_id"], external_id="all-browser-left@chatroom", name="全量测试退出", status="left"))
        db.commit()
        room_ids = [room.id for room in rooms]
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
    context.route("http://fulcrum.test/**", lambda route: _serve_application(route, client))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"http://fulcrum.test/chatrooms/plugin-scopes?plugin_id={ids['plugin']}&q=全量测试")
        select_all = page.get_by_role("button", name="全选筛选结果（353 个群）", exact=True)
        select_all.click()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 353 个群（本页 30 个）")
        page.locator(f'input[data-scope-room][value="{room_ids[0]}"]').uncheck()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 352 个群（本页 29 个）")
        page.get_by_role("link", name="下一页").click()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 352 个群（本页 30 个）")
        if os.environ.get("QA_SCREENSHOT_DIR"):
            directory = Path(os.environ["QA_SCREENSHOT_DIR"])
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(directory / "select-all-matching-desktop.png"))
            page.set_viewport_size({"width": 390, "height": 844})
            page.screenshot(path=str(directory / "select-all-matching-mobile.png"))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_navigation():
            page.get_by_role("button", name="批量禁用（352 个群）", exact=True).click()
        expect(page.locator("[data-selection-count]")).to_have_text("已选 0 个群（本页 0 个）")
        assert "已在 352 个群聊中禁用" in page.inner_text("body")
        assert "已禁用" in page.locator("tbody tr").first.inner_text()
        with ids["factory"]() as db:
            scopes = db.scalars(select(GroupPluginScope).where(GroupPluginScope.bot_plugin_id == ids["bindings"][0], GroupPluginScope.chatroom_id.in_(room_ids))).all()
            assert len(scopes) == 352 and all(not scope.enabled for scope in scopes)
            assert room_ids[0] not in {scope.chatroom_id for scope in scopes}
            assert db.get(GroupPluginScope, ids["scope"]).enabled is False
        assert not errors
    finally:
        context.close()


def test_m1b_plugins_quick_toggle_modal_and_unified_group_workbench(browser):
    """独立校验 M1-B 插件市场一键开关、绑定弹窗单选卡与群详情 4-Tab 工作台。"""
    from types import SimpleNamespace
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())
    env.filters["bj_time"] = lambda value: str(value) if value else "-"

    def base(path="/plugins", role="tenant_admin"):
        return {
            "request": SimpleNamespace(url=SimpleNamespace(path=path, query=""), query_params={}, state=SimpleNamespace(project_info=None)),
            "page_title": "插件与群能力",
            "page_title_class": "",
            "nav_items": [{"label": "插件", "href": "/plugins", "active": True}],
            "section_nav_items": [],
            "current_user": SimpleNamespace(display_name="测试员", role=role),
            "csrf_token": "test-csrf",
            "format_time": lambda v: str(v),
            "notice": "",
            "notice_tone": "",
        }

    def open_html(html, path, color_scheme="light", extra_routes=None):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce", color_scheme=color_scheme)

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
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

        ctx.route("http://fulcrum.test/**", serve)
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda err: errs.append(str(err)))
        page.goto(f"http://fulcrum.test{path}")
        return ctx, page, errs

    # 1. plugins.html 单账号一键开关（含 needs_config 回滚 + 行动链接 Toast）
    plugin = SimpleNamespace(id=5, code="weather", display_name="天气查询", version="1.0.0", description="查天气", author="Fulcrum", plugin_type="message", default_enabled=False)
    p_html = env.get_template("plugins.html").render(
        **base("/plugins"),
        plugins=[plugin],
        plugin_runtime_map={"weather": {"supports_execution": True, "manifest_errors": [], "manifest_warnings": []}},
        plugin_filters={"q": "", "plugin_type": "", "category": "", "execution_state": "", "manifest_state": ""},
        plugin_filter_options={"plugin_types": [("", "全部")], "categories": [("", "全部")], "execution_states": [("", "全部")], "manifest_states": [("", "全部")]},
        filtered_plugin_count=1,
        total_plugin_count=1,
        single_account_mode=True,
        single_account={"channel_id": 1, "bot_id": 10, "name": "主账号"},
        plugin_binding_summary={5: {"enabled_count": 0, "total_accounts": 1, "single_enabled": False, "missing_required_fields": ["接口密钥"]}},
        can_manage_plugins=True,
    )
    def mock_toggle(route):
        route.fulfill(status=200, content_type="application/json",
            body='{"ok": true, "is_enabled": false, "needs_config": true, "config_url": "/plugins/5?focus_binding=1", "notice": "还差必填配置（接口密钥）"}')
    ctx, page, errs = open_html(p_html, "/plugins", extra_routes={"/plugins/toggle-direct": mock_toggle})
    try:
        assert "需补充必填配置后生效" in page.content()
        sw = page.locator("[data-plugin-quick-toggle]").first
        sw.click(force=True)
        expect(sw).not_to_be_checked()
        expect(page.locator(".pl-toast-link")).to_be_visible()
        # P1: Toast 行动链接必须可点击（pointer-events: auto）
        assert page.locator(".app-toast:has(.pl-toast-link)").evaluate("el => getComputedStyle(el).pointerEvents") == "auto"
        assert page.locator(".pl-toast-link").evaluate("el => getComputedStyle(el).pointerEvents") == "auto"
        for w, h in ((1440, 900), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), w
        assert not errs
    finally:
        ctx.close()

    # 2. plugin_detail.html 多账号绑定弹窗：横向复选框 + 默认推荐单选卡
    d_html = env.get_template("plugin_detail.html").render(
        **base("/plugins/5"),
        plugin=plugin,
        plugin_runtime_info={"supports_execution": True, "manifest_errors": [], "manifest_warnings": [], "commands": ["/天气"], "keywords": [], "require_mention": False, "channel_types": [], "chat_types": [], "message_types": [], "capabilities": []},
        plugin_config_view={"mode": "none", "fields": [], "delivery": {"enabled": False, "min_seconds": 0, "max_seconds": 0}},
        bindable_bots=[SimpleNamespace(id=1, name="账号甲"), SimpleNamespace(id=2, name="账号乙")],
        binding_cards=[],
        bot_name_map={},
        single_account_mode=False,
        plugin_binding_summary={},
        can_manage_plugins=True,
    )
    ctx, page, errs = open_html(d_html, "/plugins/5", color_scheme="dark")
    try:
        page.get_by_role("button", name="绑定到账号").click()
        expect(page.locator("#create-plugin-binding-modal")).to_be_visible()
        assert page.locator(".pl-account-check-item").first.evaluate("el => getComputedStyle(el).display") == "flex"
        assert page.locator(".pl-scope-radio-card").first.evaluate("el => getComputedStyle(el).display") == "flex"
        assert page.locator('input[name="group_default_enabled"][value="false"]').is_checked()
        # P1: 未勾任何账号时禁用「保存绑定」并提示
        expect(page.locator("[data-pl-bind-submit]")).to_be_disabled()
        expect(page.locator("[data-pl-account-hint]")).to_be_visible()
        page.locator('.pl-account-check-item input[type="checkbox"]').first.check()
        expect(page.locator("[data-pl-bind-submit]")).to_be_enabled()
        expect(page.locator("[data-pl-account-hint]")).to_be_hidden()
        assert not errs
    finally:
        ctx.close()

    # 3. chatroom_detail.html 4-Tab 统一工作台 + 诊断条 + overflow: visible + 三分组
    feature = {
        "key": "ai_chat", "name": "AI 对话", "description": "群内 @ 机器人聊天", "enabled": True, "has_inputs": True,
        "sections": [{"title": "", "switches": [], "inputs": [{"key": "persona", "name": "persona", "label": "人格", "kind": "text", "value": "", "hint": ""}]}],
        "ai_catalog": [{"id": 1, "name": "DS", "enabled": True, "models": ["deepseek-chat"]}],
        "provider_id": "", "model": "", "default_ai_models": ["deepseek-chat"], "default_ai_summary": "DS · deepseek-chat",
    }
    binding_item = {
        "binding_id": 12, "plugin_name": "天气查询", "plugin_code": "weather",
        "settings": {
            "enabled": True, "available": True, "binding_enabled": False, "version": "1.0.0",
            "custom": True, "config_custom": False, "description": "查询城市天气", "triggers": ["/天气"],
            "require_mention": False, "message_plugin": False, "commands": [], "keywords_supported": False,
            "keywords_value": "", "plugin_id": 5,
            "config_view": {"mode": "none", "fields": [], "delivery": {"enabled": False, "min_seconds": 0, "max_seconds": 0}},
        },
    }
    g_html = env.get_template("chatroom_detail.html").render(
        **base("/channels/1/chatrooms/9"),
        back_href="/chatrooms",
        channel=SimpleNamespace(id=1, channel_type="wechat_webridge"),
        chatroom=SimpleNamespace(status="active", name="VIP群"),
        detail={
            "chatroom_id": 9, "name": "VIP群", "chatroom_external_id": "vip@chatroom", "avatar_url": "",
            "member_record_count": 20, "management_status": "observe", "management_status_label": "只采集消息",
            "last_synced_at": None, "message_center_href": "/messages?conversation_id=9", "members": [],
            "bindings": [binding_item], "binding_summary": {"effective_enabled_count": 1, "total": 1},
            "sync_action": "", "sync_button_label": "", "role_counts": {}, "show_points": False,
            "profile": {"owner_name": "群主", "notice": {"supported": False}, "pinned": {"supported": False}},
            "can_rename": False, "owner_external_id": "", "observed_source": "", "sync_depth_label": "", "remark": "", "status_label": "",
        },
        can_sync=False,
        return_to="",
        current_list_url="/channels/1/chatrooms/9",
        active_tab="capabilities",
        group_mode="observe",
        group_modes=[{"value": "enabled", "label": "正常运行", "hint": "正常回复"}, {"value": "observe", "label": "只采集消息", "hint": "不回复"}],
        features=[feature],
        ledgers={},
        trigger_rules=[],
        addable_plugins=[{"id": 6, "name": "搜索", "description": "联网搜索", "enable_url": "/channels/1/chatrooms/9/plugins/enable-group"}],
        diagnostics=[{"code": "group_not_running", "level": "warning", "message": "本群当前为「只采集消息」，机器人不会回复", "fix_kind": "post", "fix_label": "一键开启正常运行", "fix_url": "/channels/1/chatrooms/9/management", "fix_payload": {"management_status": "enabled"}}],
    )
    ctx, page, errs = open_html(g_html, "/channels/1/chatrooms/9", color_scheme="dark")
    try:
        assert page.locator(".chatroom-tabs a").count() == 4
        expect(page.locator("[data-diag-banner]")).to_be_visible()
        # 桌面右栏 overflow 必须为 visible 防止下拉建议裁切
        assert page.locator(".gf-workbench > .gf-card > .gf-collapse").first.evaluate("el => getComputedStyle(el).overflow") == "visible"
        # 分组头与可添加技能区必须留在第 1 列
        assert page.locator(".gf-rail-group-head").first.evaluate("el => getComputedStyle(el).gridColumnStart") == "1"
        assert page.locator(".gf-rail-addable").evaluate("el => getComputedStyle(el).gridColumnStart") == "1"
        for w, h in ((1440, 900), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), w
        assert not errs
    finally:
        ctx.close()
