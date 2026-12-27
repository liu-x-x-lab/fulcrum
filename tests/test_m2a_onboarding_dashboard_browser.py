"""M2-A 新用户 4 步引导与总览待办驾驶舱浏览器回归。"""

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

expect = pytest.importorskip("playwright.sync_api").expect

from test_select_layout import browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _make_env():
    return Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())


def _base_ctx(path="/dashboard", title="总览", role="tenant_admin"):
    return {
        "request": SimpleNamespace(url=SimpleNamespace(path=path, query=""), state=SimpleNamespace(project_info=None)),
        "page_title": title,
        "page_title_class": "",
        "nav_items": [{"label": "总览", "href": "/dashboard", "active": True}],
        "section_nav_items": [],
        "current_user": SimpleNamespace(display_name="管理员", role=role),
        "csrf_token": "test-csrf",
        "format_time": lambda value: str(value) if value else "-",
        "notice": "",
        "notice_tone": "",
    }


def _open_page(browser, html, path, color_scheme="light"):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce", color_scheme=color_scheme)

    def serve(route):
        url = urlsplit(route.request.url)
        if url.path.startswith("/static/"):
            asset = ROOT / "app" / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=str(asset))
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


def _assert_no_overflow(page, label=""):
    for width, height in ((1440, 900), (1024, 768), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (label, width)


def _sample_onboarding(completed=1, all_done=False, can_admin=True, can_operate=True):
    steps = [
        {"index": 1, "key": "connect_channel", "title": "接入第一个账号", "description": "连接个人微信、企业微信或 Telegram",
         "done": completed >= 1, "is_current": completed == 0, "done_label": "已接入 1 个账号",
         "action_label": "去接入账号", "action_href": "/channels/connect", "action_allowed": can_admin,
         "action_disabled_hint": "由企业管理员配置", "secondary_label": "", "secondary_href": "", "secondary_allowed": False},
        {"index": 2, "key": "enable_chatroom", "title": "开启 1 个正常运行群", "description": "将群切为正常运行",
         "done": completed >= 2, "is_current": completed == 1, "done_label": "已开启 1 个群",
         "action_label": "去开启群聊", "action_href": "/channels/1?tab=groups", "action_allowed": can_operate,
         "action_disabled_hint": "由运营或管理员配置", "secondary_label": "", "secondary_href": "", "secondary_allowed": False},
        {"index": 3, "key": "enable_capability", "title": "启用 AI 助手或 1 个技能", "description": "60 秒接入 AI 对话或开启技能",
         "done": completed >= 3, "is_current": completed == 2, "done_label": "AI 已就绪",
         "action_label": "60 秒接入 AI", "action_href": "/tenant/ai", "action_allowed": can_admin,
         "action_disabled_hint": "由企业管理员配置", "secondary_label": "逛插件市场", "secondary_href": "/plugins", "secondary_allowed": can_operate},
        {"index": 4, "key": "first_interaction", "title": "群里 @ 机器人验证效果", "description": "发一条消息验证回复",
         "done": completed >= 4, "is_current": completed == 3, "done_label": "已收到首条互动",
         "action_label": "去消息中心查看", "action_href": "/messages", "action_allowed": True,
         "action_disabled_hint": "", "secondary_label": "", "secondary_href": "", "secondary_allowed": False},
    ]
    current = next((s for s in steps if not s["done"]), None)
    return {
        "tenant_id": 7,
        "completed_count": completed,
        "total_count": 4,
        "all_done": all_done,
        "percent": completed * 25,
        "current_step": current,
        "steps": steps,
    }


def _dashboard_base(ob, todos=None, acct_rows=None):
    return {
        **_base_ctx("/dashboard", "总览"),
        "tenant_id": 7,
        "onboarding": ob,
        "todo_items": todos if todos is not None else [],
        "account_rows": acct_rows if acct_rows is not None else [],
        "dashboard_metrics": {
            "inbound_today": 18, "inbound_24h": 42, "outbound_24h": 30,
            "active_bots_24h": 1, "active_users_24h": 9, "active_groups_24h": 3,
            "plugin_triggers_24h": 12, "plugin_success_rate_24h": 95,
            "abnormal_channels": 1, "open_alerts": 0,
        },
        "trend_series": {
            "items": [{"inbound": 5, "plugin_trigger": 2}],
            "inbound_chart": {"items": [], "max_value": 0},
            "plugin_chart": {"items": [], "max_value": 0},
        },
        "rankings": {
            "plugins": [{"label": "天气查询", "sub_label": "24h", "value": 8, "href": "/plugins/5"}],
            "bots": [{"label": "售后一号", "value": 42, "href": "/channels/1"}],
            "accounts": [{"label": "售后一号", "value": 42, "href": "/channels/1"}],
            "users": [{"identity": {"name": "张三", "secondary": "", "avatar_url": "", "initials": "张"}, "value": 6, "href": "/contacts?q=张三"}],
            "chatrooms": [{"identity": {"name": "VIP群", "secondary": "", "avatar_url": "", "initials": "V"}, "value": 20, "href": "/channels/1/chatrooms/9"}],
        },
        "ops_snapshot": {"online_channels": 1, "abnormal_channels": 1, "recent_errors_24h": 0, "failed_jobs": 0, "pending_jobs": 0, "enabled_channels": 2},
    }


def test_onboarding_page_progress_readonly_and_guide_grid(browser):
    env = _make_env()
    sub = SimpleNamespace(plan=SimpleNamespace(name="专业版", bot_limit=5), expires_at="2027-01-27 00:00")
    html = env.get_template("account_onboarding.html").render(
        **_base_ctx("/account/onboarding", "快速上手指南"),
        subscription=sub,
        used_bot_count=2,
        bot_limit=5,
        onboarding=_sample_onboarding(1, False, can_admin=True, can_operate=True),
        subscription_readonly=False,
    )
    ctx, page, errs = _open_page(browser, html, "/account/onboarding", color_scheme="dark")
    try:
        assert "专业版" in page.locator(".ob-plan-bar").inner_text()
        assert "账号额度 2 / 5" in page.locator(".ob-plan-bar").inner_text()
        assert page.locator(".ob-step-item.is-done").count() == 1
        assert page.locator(".ob-step-item.is-current").count() == 1
        assert page.locator(".ob-step-item.is-pending").count() == 2
        assert page.locator(".ob-guide-card").count() == 4
        # 仅当前未完成步使用实色主按钮
        assert page.locator(".ob-step-item .btn:not(.btn-secondary)").count() == 1
        _assert_no_overflow(page, "onboarding-dark")
        assert not errs
    finally:
        ctx.close()

    # 只读降级态（订阅到期 + readonly 角色：写步骤按钮全部隐藏）
    ro_ob = _sample_onboarding(0, False, can_admin=True, can_operate=True)
    ro_ob["steps"][3]["action_allowed"] = False
    ro_html = env.get_template("account_onboarding.html").render(
        **_base_ctx("/account/onboarding", "快速上手指南", role="readonly"),
        subscription=sub,
        used_bot_count=2,
        bot_limit=5,
        onboarding=ro_ob,
        subscription_readonly=True,
    )
    rctx, rpage, rerrs = _open_page(browser, ro_html, "/account/onboarding")
    try:
        assert rpage.locator(".diag-banner").is_visible()
        assert rpage.locator(".ob-step-item .btn").count() == 0
        assert "请先续费恢复使用" in rpage.locator(".ob-checklist-card").inner_text()
        assert not rerrs
    finally:
        rctx.close()

    # 普通只读成员态（无管理/运营权限：提示由管理员配置）
    member_ob = _sample_onboarding(0, False, can_admin=False, can_operate=False)
    member_ob["steps"][3]["action_allowed"] = False
    m_html = env.get_template("account_onboarding.html").render(
        **_base_ctx("/account/onboarding", "快速上手指南", role="readonly"),
        subscription=sub,
        used_bot_count=2,
        bot_limit=5,
        onboarding=member_ob,
        subscription_readonly=False,
    )
    mctx, mpage, merrs = _open_page(browser, m_html, "/account/onboarding")
    try:
        assert mpage.locator(".ob-step-item .btn").count() == 0
        assert "由企业管理员配置" in mpage.locator(".ob-checklist-card").inner_text()
        assert not merrs
    finally:
        mctx.close()


def test_dashboard_onboarding_dismiss_celebration_todos_and_accounts(browser):
    env = _make_env()
    todos = [
        {"key": "abnormal_channels", "label": "1 个账号连接异常或离线", "count": 1, "href": "/channels", "tone": "danger", "action_label": "去排查"},
        {"key": "pending_group_invitations", "label": "2 条入群邀请待审批", "count": 2, "href": "/chatrooms/invitations", "tone": "warning", "action_label": "去审批"},
    ]
    acct_rows = [
        {"identity": {"name": "售后一号", "secondary": "手机微桥", "avatar_url": "", "initials": "售"},
         "status_label": "在线", "status_tone": "success", "plugins": 3, "chatrooms": 5, "conversations": 12, "messages": 88, "href": "/channels/1"}
    ]
    html = env.get_template("dashboard.html").render(**_dashboard_base(_sample_onboarding(1, False), todos=todos, acct_rows=acct_rows))
    assert "/bots" not in html
    assert "badge-active" not in html
    ctx, page, errs = _open_page(browser, html, "/dashboard")
    try:
        ob_card = page.locator("[data-dash-onboarding]")
        expect(ob_card).to_be_visible()
        expect(page.locator(".dash-todo-bar.is-attention")).to_be_visible()
        expect(page.locator(".dash-todo-pill.is-danger")).to_have_count(1)
        # 展开 4 步
        toggle = page.locator("[data-onboarding-toggle]")
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(page.locator("[data-onboarding-steps]")).to_be_visible()
        # KPI 内阴影聚焦环防裁切（使用键盘 Tab 触发真实 :focus-visible）
        first_kpi = page.locator("a.metric-item-link").first
        page.locator(".dash-todo-pill").last.focus()
        page.keyboard.press("Tab")
        expect(first_kpi).to_be_focused()
        fv = first_kpi.evaluate("el => ({ visible: el.matches(':focus-visible'), shadow: getComputedStyle(el).boxShadow })")
        assert fv["visible"] is True
        assert "inset" in fv["shadow"]
        # 点击「暂不提示」写入 localStorage 并在重载后保持隐藏
        page.locator("[data-onboarding-dismiss]").click()
        expect(ob_card).to_be_hidden()
        assert page.evaluate("localStorage.getItem('fulcrum:onboarding-dismissed:7')") == "1"
        page.reload()
        expect(page.locator("[data-dash-onboarding]")).to_be_hidden()
        _assert_no_overflow(page, "dashboard-light")
        assert not errs
    finally:
        ctx.close()

    # 零待办 + 满 4 步未见过未完成态（老用户）=> 引导卡 0 显示 + 平静待办条 + 暗黑模式
    done_html = env.get_template("dashboard.html").render(**_dashboard_base(_sample_onboarding(4, True), todos=[], acct_rows=[]))
    dctx, dpage, derrs = _open_page(browser, done_html, "/dashboard", color_scheme="dark")
    try:
        expect(dpage.locator("[data-dash-onboarding]")).to_be_hidden()
        expect(dpage.locator(".dash-todo-bar.is-clear")).to_be_visible()
        assert "一切运行正常" in dpage.locator(".dash-todo-bar.is-clear").inner_text()
        assert dpage.get_by_role("link", name="接入第一个账号").get_attribute("href") == "/channels/connect"
        # 曾见过未完成态的用户完成后应出现一次性祝贺条
        dpage.evaluate("localStorage.setItem('fulcrum:onboarding-seen-incomplete:7', '1')")
        dpage.reload()
        expect(dpage.locator("[data-dash-onboarding-done]")).to_be_visible()
        dpage.locator("[data-onboarding-celebrate-close]").click()
        expect(dpage.locator("[data-dash-onboarding]")).to_be_hidden()
        assert dpage.evaluate("localStorage.getItem('fulcrum:onboarding-celebrated:7')") == "1"
        _assert_no_overflow(dpage, "dashboard-dark")
        assert not derrs
    finally:
        dctx.close()
