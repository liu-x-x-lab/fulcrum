"""M3 全站交互底座与三大高频表单浏览器回归。"""

import json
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
    env.filters["bj_time"] = lambda value: str(value or "15:00")
    return env


def _base_ctx(path="/contacts", title="测试页", role="operator"):
    from starlette.datastructures import QueryParams, URL

    return {
        "request": SimpleNamespace(url=URL(f"http://fulcrum.test{path}"), query_params=QueryParams(""), state=SimpleNamespace(project_info=None)),
        "page_title": title,
        "page_title_class": "",
        "nav_items": [{"label": "首页", "href": "/dashboard", "active": False}],
        "section_nav_items": [],
        "current_user": SimpleNamespace(display_name="运营员", role=role),
        "csrf_token": "test-csrf",
        "format_time": lambda value: str(value) if value else "-",
        "notice": "",
        "notice_tone": "",
        "current_list_url": path,
        "back_href": "/dashboard",
        "return_to": "",
    }


def _open(browser, routes, initial_path, color_scheme="light"):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce", color_scheme=color_scheme)

    def serve(route):
        url = urlsplit(route.request.url)
        if url.path.startswith("/static/"):
            asset = ROOT / "app" / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=str(asset))
                return
        handler = routes.get(url.path)
        if callable(handler):
            handler(route, url)
            return
        if isinstance(handler, str):
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=handler)
            return
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body="<html><body>ok</body></html>")

    context.route("http://fulcrum.test/**", serve)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"http://fulcrum.test{initial_path}")
    return context, page, errors


def _assert_no_overflow(page, label=""):
    for width, height in ((1440, 900), (1024, 768), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (label, width)


def test_m3_toast_queue_pause_close_and_dialog_focus_return(browser):
    env = _make_env()
    html = env.get_template("points_ledger.html").render(
        **_base_ctx("/points/ledger", "积分账单"),
        groups=[SimpleNamespace(id="g1", name="群A"), SimpleNamespace(id="g2", name="群B")],
        directory=SimpleNamespace(keyword="", group_id="g1", source="", source_options=[], rows=[]),
    )
    ctx, page, errs = _open(browser, {"/points/ledger": html}, "/points/ledger")
    try:
        # 1. Toast 队列上限 3 条（FIFO）+ 行动链接 + 显式关闭钮 + 悬停暂停
        page.evaluate("""() => {
            appToast("提示1", "info");
            appToast("提示2", "info");
            appToast("提示3", "success", { actionUrl: "/points", actionLabel: "去查看" });
            appToast("错误4", "danger");
        }""")
        expect(page.locator(".app-toast:not([data-dismissing='1'])")).to_have_count(3)
        danger_toast = page.locator(".app-toast-danger")
        expect(danger_toast).to_be_visible()
        assert danger_toast.get_attribute("role") == "alert"
        assert danger_toast.evaluate("el => getComputedStyle(el).pointerEvents") == "auto"
        link = page.locator(".pl-toast-link")
        expect(link).to_have_text("去查看")
        assert link.evaluate("el => getComputedStyle(el).pointerEvents") == "auto"
        danger_toast.locator(".app-toast-close").click()
        page.wait_for_timeout(300)
        expect(page.locator(".app-toast-danger")).to_have_count(0)

        # 2. dialog.js 关闭归还焦点（若在已收起 <details> 内则退回 <summary>）
        page.evaluate("""() => {
            const d = document.createElement("details");
            const s = document.createElement("summary");
            s.id = "test-summary";
            s.textContent = "菜单";
            const b = document.createElement("button");
            b.id = "test-inside";
            b.type = "button";
            b.textContent = "触发";
            d.append(s, b);
            d.open = true;
            document.body.appendChild(d);
            b.focus();
            d.open = false;
            window.__dlgPromise = appDialog.confirm({ title: "确认?", message: "测试焦点归还", tone: "danger" });
        }""")
        dialog = page.locator("dialog.app-dialog")
        expect(dialog).to_be_visible()
        expect(dialog.locator('[data-role="cancel"]')).to_be_focused()
        dialog.locator('[data-role="cancel"]').click()
        expect(page.locator("#test-summary")).to_be_focused()

        # 3. select[data-auto-submit] 自动提交且复位 page=1
        page.evaluate("""() => {
            const form = document.querySelector('form[action="/points/ledger"]');
            const p = document.createElement("input");
            p.type = "hidden"; p.name = "page"; p.value = "4";
            form.appendChild(p);
        }""")
        with page.expect_request(lambda r: "/points/ledger?" in r.url and "page=1" in r.url and "group_id=g2" in r.url):
            page.locator('select[name="group_id"]').evaluate("el => { el.value = 'g2'; el.dispatchEvent(new Event('change', { bubbles: true })); }")
        assert not errs
    finally:
        ctx.close()


def test_m3_friend_remark_modal_async_and_error_keep_open(browser):
    env = _make_env()
    item = {
        "nickname": "张三",
        "remark": "",
        "remark_action": "/channels/1/wechat-ipad/friends/9/remark",
        "channel_name": "主微信号",
        "group_count": 2,
        "points": 10,
        "identity": {"name": "张三", "avatar_url": "", "initial": "张"},
        "chat_action": "",
    }
    html = env.get_template("contact_directory.html").render(
        **_base_ctx("/contacts", "好友"),
        can_edit=True,
        subscription_readonly=False,
        channels=[SimpleNamespace(id=1, name="主微信号", channel_type="wechat_ipad")],
        sync_channels=[],
        pending_friend_requests=0,
        directory=SimpleNamespace(keyword="", channel_id=0, rows=[item], paging=SimpleNamespace(total=1, page=1, pages=1)),
    )
    state = {"fail": True}

    def remark_handler(route, _url):
        if state["fail"]:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": False, "done": True, "summary": "手机离线，无法修改备注", "notice": "手机离线，无法修改备注"
            }))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "done": True, "summary": "已更新", "notice": "已更新", "remark": "VIP客户"
            }))

    ctx, page, errs = _open(browser, {
        "/contacts": html,
        "/channels/1/wechat-ipad/friends/9/remark": remark_handler,
    }, "/contacts")
    try:
        trigger = page.locator(".remark-trigger").first
        expect(trigger).to_have_class(pytest.importorskip("re").compile("is-empty"))
        trigger.click()
        modal = page.locator("#friend-remark-modal")
        expect(modal).to_be_visible()
        # 失败留窗并保留输入
        page.locator("#fr-input").fill("VIP客户")
        page.locator("#fr-save").click()
        expect(page.locator("#fr-error")).to_be_visible()
        expect(page.locator("#fr-error")).to_contain_text("手机离线")
        expect(modal).to_be_visible()
        expect(page.locator("#fr-input")).to_have_value("VIP客户")
        # 成功关闭并原地更新 + 焦点归还
        state["fail"] = False
        page.locator("#fr-save").click()
        expect(modal).to_be_hidden()
        expect(trigger).to_contain_text("VIP客户")
        expect(trigger).to_be_focused()
        _assert_no_overflow(page, "m3-contacts")
        assert not errs
    finally:
        ctx.close()


def test_m3_points_overdraft_guard_and_relay_prereq_search_dirty(browser):
    env = _make_env()
    # 1. 积分调整弹窗：快捷额片 + 实时预览 + 超扣禁点拦截 + 焦点归还
    row = {
        "user_id": "wx_1", "group_id": "g1", "points": 30, "role_label": "",
        "secondary_label": "大客户", "account_handle": "zhangsan",
        "identity": {"name": "张三", "avatar_url": "", "initial": "张", "show_id": False, "external_id": ""},
        "group": SimpleNamespace(name="运营群"),
    }
    pts_html = env.get_template("points_accounts.html").render(
        **_base_ctx("/points", "积分管理"),
        can_edit=True,
        subscription_readonly=False,
        groups=[SimpleNamespace(id="g1", name="运营群")],
        directory=SimpleNamespace(keyword="", group_id="g1", rows=[row], summary=SimpleNamespace(accounts=1, points=30), paging=SimpleNamespace(total=1, page=1, pages=1)),
    )
    pctx, ppage, perrs = _open(browser, {"/points": pts_html}, "/points", color_scheme="dark")
    try:
        btn = ppage.locator("[data-points-adjust]").first
        btn.click()
        modal = ppage.locator("#points-adjust-modal")
        expect(modal).to_be_visible()
        # 发放 +50 实时预览 30 -> 80
        ppage.get_by_role("button", name="+50", exact=True).click()
        expect(ppage.locator("#pa-preview-bar")).to_contain_text("80")
        # 切扣减：50 > 30 触发超扣拦截
        ppage.locator(".points-mode-option", has_text="扣减").click()
        expect(ppage.locator("#pa-preview-bar.is-overdraft")).to_be_visible()
        expect(ppage.locator("#pa-preview-warn")).to_contain_text("最多可扣减 30")
        expect(ppage.locator("#pa-submit")).to_be_disabled()
        # 点「全部扣清」解除拦截 -> 30 -> 0
        ppage.locator(".pa-quick-chip", has_text="全部扣清").click()
        expect(ppage.locator("#pa-preview-bar")).to_contain_text("0")
        expect(ppage.locator("#pa-submit")).to_be_enabled()
        # 关闭归还焦点
        ppage.locator("#points-adjust-modal [data-modal-close]").first.click()
        expect(btn).to_be_focused()
        _assert_no_overflow(ppage, "m3-points-dark")
        assert not perrs
    finally:
        pctx.close()

    # 2. 跨群聊天 < 2 个可用群前置引导
    relay_low = env.get_template("group_relays.html").render(
        **_base_ctx("/chatrooms/relays", "跨群聊天"),
        can_edit=True,
        subscription_readonly=False,
        creating_new=True,
        rooms=[],
        active_room=None,
        form_error="",
        usable_group_count=1,
        active_usable_group_count=1,
        draft=SimpleNamespace(name="", prefix_template="", skip_commands=True, relay_media=True, relay_quote=True, show_source_group=True, is_enabled=True, members_map={}),
        available_groups=[{
            "channel_name": "主账号", "bot_name": "Bot1", "channel_type": "wechat_webridge", "channel_enabled": True,
            "chatrooms": [{"id": 1, "name": "只有一群", "member_count": 5, "is_active": True, "occupied_by_other": False, "occupied_room_name": ""}],
        }],
    )
    lctx, lpage, lerrs = _open(browser, {"/chatrooms/relays": relay_low}, "/chatrooms/relays")
    try:
        expect(lpage.locator(".relay-prereq-card")).to_be_visible()
        expect(lpage.locator("#relay-submit-btn")).to_be_disabled()
        assert not lerrs
    finally:
        lctx.close()

    # 3. 跨群聊天多群搜索保选 + < 2 禁提交 + 脏表单离开保护
    relay_ok = env.get_template("group_relays.html").render(
        **_base_ctx("/chatrooms/relays", "跨群聊天"),
        can_edit=True,
        subscription_readonly=False,
        creating_new=True,
        rooms=[],
        active_room=None,
        form_error="",
        usable_group_count=3,
        active_usable_group_count=3,
        draft=SimpleNamespace(name="", prefix_template="", skip_commands=True, relay_media=True, relay_quote=True, show_source_group=True, is_enabled=True, members_map={}),
        available_groups=[{
            "channel_name": "主账号", "bot_name": "Bot1", "channel_type": "wechat_webridge", "channel_enabled": True,
            "chatrooms": [
                {"id": 1, "name": "产品讨论群", "member_count": 10, "is_active": True, "occupied_by_other": False, "occupied_room_name": ""},
                {"id": 2, "name": "售后支持群", "member_count": 8, "is_active": True, "occupied_by_other": False, "occupied_room_name": ""},
                {"id": 3, "name": "VIP客户群", "member_count": 6, "is_active": True, "occupied_by_other": False, "occupied_room_name": ""},
            ],
        }],
    )
    octx, opage, oerrs = _open(browser, {"/chatrooms/relays": relay_ok}, "/chatrooms/relays")
    try:
        expect(opage.locator("#relay-submit-btn")).to_be_disabled()
        opage.locator('input[name="chatroom_ids"][value="1"]').check()
        # 搜索过滤「售后」不会丢失已勾选的「产品讨论群」
        opage.locator("#relay-group-search").fill("售后")
        expect(opage.locator("#relay-match-stats")).to_contain_text("已选 1 · 匹配 1 / 3")
        opage.locator('input[name="chatroom_ids"][value="2"]').check()
        expect(opage.locator("#relay-submit-btn")).to_be_enabled()
        # 脏表单保护拦截点击顶栏链接
        opage.locator('.app-primary-nav a[href="/dashboard"]').click()
        expect(opage.locator("dialog.app-dialog")).to_be_visible()
        expect(opage.locator("dialog.app-dialog")).to_contain_text("放弃未保存的修改")
        opage.locator('dialog.app-dialog [data-role="cancel"]').click()
        _assert_no_overflow(opage, "m3-relay")
        assert not oerrs
    finally:
        octx.close()
