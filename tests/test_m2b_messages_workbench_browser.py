"""M2-B 消息中心真工作台级局部交互浏览器回归。"""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

expect = pytest.importorskip("playwright.sync_api").expect

from test_select_layout import browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _make_env():
    env = Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())
    env.filters["message_display"] = lambda content, _mtype="text": str(content or "")
    env.filters["bj_time"] = lambda value: str(value or "15:00")
    return env


def _base_ctx(path="/messages", title="消息中心", role="operator"):
    return {
        "request": SimpleNamespace(url=SimpleNamespace(path=path, query=""), state=SimpleNamespace(project_info=None)),
        "page_title": title,
        "page_title_class": "",
        "nav_items": [{"label": "消息中心", "href": "/messages", "active": True}],
        "section_nav_items": [],
        "current_user": SimpleNamespace(display_name="运营员", role=role),
        "csrf_token": "test-csrf",
        "format_time": lambda value: str(value) if value else "-",
        "notice": "",
        "notice_tone": "",
        "back_href": "",
        "return_to": "",
        "bot_id": "",
        "channel_id": "",
        "chat_type": "",
        "kind_labels": {"group": "群聊", "direct": "私聊", "official": "公众号"},
        "kind_tabs": [
            {"label": "全部", "href": "/messages", "icon": "list", "active": True},
            {"label": "群聊", "href": "/messages?chat_type=group", "icon": "users", "active": False},
        ],
    }


def _make_msg(mid, content, direction="in", sender_id="wx_alice", status="sent", created_at="15:00"):
    return SimpleNamespace(
        id=mid, content=content, message_type="text", direction=direction,
        sender_id=sender_id, status=status, external_status="ok", created_at=created_at,
    )


def _make_summary(cid, name, kind="group", chat_type="group", latest=None, channel_type="wechat_webridge"):
    return {
        "conversation": SimpleNamespace(id=cid, chat_type=chat_type, channel_type=channel_type),
        "identity": {"avatar_url": ""},
        "initial": name[:1],
        "display_name": name,
        "kind": kind,
        "chat_type": chat_type,
        "time": "15:00",
        "time_title": "2026-12-27 15:00",
        "latest": latest,
        "latest_message_id": latest.id if latest else 0,
    }


def _render_rows(env, msgs, can_edit=True, is_group=False):
    ids = {
        m.id: {
            "name": "我方" if m.direction == "out" else "Alice",
            "initial": "我" if m.direction == "out" else "A",
            "avatar_url": "",
            "is_own": m.direction == "out",
            "show_id": False,
        }
        for m in msgs
    }
    now_ms = int(time.time() * 1000)
    views = {
        m.id: {
            "kind": "text", "text": m.content,
            "revoke_until": (now_ms + 90000) if m.direction == "out" else 0,
            "revoke_state": "", "version": "1",
        }
        for m in msgs
    }
    tpl = env.from_string("{% from '_message_rows.html' import message_rows %}{{ message_rows(msgs, ids, views, can_edit, is_group) }}")
    return tpl.render(msgs=msgs, ids=ids, views=views, can_edit=can_edit, is_group=is_group), ids, views


def _assert_no_overflow(page, label=""):
    for width, height in ((1440, 900), (1024, 768), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (label, width)


def test_messages_workbench_async_switch_race_draft_search_unread(browser):
    env = _make_env()
    m1 = _make_msg(101, "群聊消息一", "in", "wx_alice")
    m2 = _make_msg(102, "我方回复", "out", "self")
    m20 = _make_msg(20, "私聊历史", "in", "wx_bob")
    m30 = _make_msg(30, "售后群消息", "in", "wx_carol")
    summaries = [
        _make_summary(1, "产品讨论群", "group", "group", m2),
        _make_summary(2, "张三私聊", "direct", "direct", m20),
        _make_summary(3, "售后支持群", "group", "group", m30),
    ]
    _, ids1, views1 = _render_rows(env, [m1, m2], True, True)
    html2, _, _ = _render_rows(env, [m20], True, False)
    html3, _, _ = _render_rows(env, [m30], True, True)
    page_html = env.get_template("messages.html").render(
        **_base_ctx(),
        tenant_id=7,
        can_send=True,
        readonly_reason="",
        conversation_summaries=summaries,
        selected_conversation_id=1,
        selected_chatroom=SimpleNamespace(channel_id=1, id=5),
        selected_total=2,
        has_more_messages=False,
        messages=[m1, m2],
        message_identities=ids1,
        message_views=views1,
    )

    state = {"conv2_latest": 20, "delay_conv2": True}
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")

    def serve(route):
        url = urlsplit(route.request.url)
        qs = parse_qs(url.query)
        if url.path.startswith("/static/"):
            asset = ROOT / "app" / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=str(asset))
                return
        if url.path == "/messages":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=page_html)
            return
        if url.path == "/messages/capabilities":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "capabilities": {"quote": True, "mention": True, "revoke": True, "image": True, "file": True, "video": True, "voice": True, "emoji": True}
            }))
            return
        if url.path == "/messages/history":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"html": "", "updates_html": "", "removed_ids": [], "has_more": False}))
            return
        if url.path == "/messages/conversations":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "conversations": [
                    {"id": 1, "display_name": "产品讨论群", "kind": "group", "chat_type": "group", "initial": "产", "avatar_url": "", "time": "15:00", "time_title": "", "preview": "我方回复", "latest_message_id": 102},
                    {"id": 2, "display_name": "张三私聊", "kind": "direct", "chat_type": "direct", "initial": "张", "avatar_url": "", "time": "15:02", "time_title": "", "preview": "新私聊", "latest_message_id": state["conv2_latest"]},
                    {"id": 3, "display_name": "售后支持群", "kind": "group", "chat_type": "group", "initial": "售", "avatar_url": "", "time": "15:01", "time_title": "", "preview": "售后群消息", "latest_message_id": 30},
                ]
            }))
            return
        if url.path == "/messages/thread":
            cid = qs.get("conversation_id", ["1"])[0]
            if cid == "2" and state["delay_conv2"]:
                time.sleep(0.35)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "conversation_id": 2, "display_name": "张三私聊", "kind": "direct", "kind_label": "私聊",
                    "chat_type": "direct", "channel_type": "wechat_webridge", "chatroom_href": "", "total": 1,
                    "has_more": False, "can_send": True, "readonly_reason": "",
                    "capabilities": {"quote": True, "mention": False, "revoke": True}, "html": html2,
                }))
                return
            if cid == "3":
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "conversation_id": 3, "display_name": "售后支持群", "kind": "group", "kind_label": "群聊",
                    "chat_type": "group", "channel_type": "wechat_webridge", "chatroom_href": "/channels/1/chatrooms/8", "total": 1,
                    "has_more": False, "can_send": True, "readonly_reason": "",
                    "capabilities": {"quote": True, "mention": True, "revoke": True}, "html": html3,
                }))
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "conversation_id": 1, "display_name": "产品讨论群", "kind": "group", "kind_label": "群聊",
                "chat_type": "group", "channel_type": "wechat_webridge", "chatroom_href": "/channels/1/chatrooms/5", "total": 2,
                "has_more": False, "can_send": True, "readonly_reason": "",
                "capabilities": {"quote": True, "mention": True, "revoke": True}, "html": _render_rows(env, [m1, m2], True, True)[0],
            }))
            return
        route.fulfill(status=200, content_type="application/json", body="{}")

    context.route("http://fulcrum.test/**", serve)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto("http://fulcrum.test/messages")
        # 初始无误红未读角标
        assert page.locator("[data-unread-badge]:visible").count() == 0
        # 左侧搜索过滤 & 无结果空态 & Escape 清空
        search = page.locator("#wechat-conversation-search")
        search.fill("不存在的群")
        expect(page.locator("#msg-search-empty")).to_be_visible()
        search.press("Escape")
        expect(page.locator("#msg-search-empty")).to_be_hidden()
        assert page.locator(".wechat-conversation-item:visible").count() == 3

        # 监听 messages:thread-loaded
        page.evaluate("window.__threadEvents = []; document.addEventListener('messages:thread-loaded', e => window.__threadEvents.push(e.detail.conversationId))")
        # 输入草稿
        textarea = page.locator("#wechat-composer textarea")
        textarea.fill("这是草稿内容")
        # 连切 conv 2（慢）-> conv 3（快）：防竞态串台
        page.locator('.wechat-conversation-item[data-conversation-id="2"]').click()
        page.locator('.wechat-conversation-item[data-conversation-id="3"]').click()
        expect(page.locator("#msg-thread-title")).to_have_text("售后支持群")
        page.wait_for_timeout(450)
        expect(page.locator("#msg-thread-title")).to_have_text("售后支持群")
        assert page.evaluate("window.__threadEvents").count(3) == 1
        assert page.evaluate("sessionStorage.getItem('fulcrum:msg-draft:7:1')") == "这是草稿内容"
        expect(page.locator('.wechat-conversation-item[data-conversation-id="1"] .msg-draft-tag')).to_have_text("[草稿]")

        # 切回 conv 1 恢复草稿
        state["delay_conv2"] = False
        page.locator('.wechat-conversation-item[data-conversation-id="1"]').click()
        expect(page.locator("#msg-thread-title")).to_have_text("产品讨论群")
        expect(textarea).to_have_value("这是草稿内容")

        # 非当前会话新消息未读角标（通过 visibilitychange 触发 refreshConversations）
        state["conv2_latest"] = 21
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        badge2 = page.locator('.wechat-conversation-item[data-conversation-id="2"] [data-unread-badge]')
        expect(badge2).to_be_visible()
        expect(badge2).to_have_text("1")
        page.locator('.wechat-conversation-item[data-conversation-id="2"]').click()
        expect(badge2).to_be_hidden()

        _assert_no_overflow(page, "m2b-switch")
        assert not errors
    finally:
        context.close()


def test_messages_workbench_revoke_confirm_pill_conn_mobile_readonly(browser):
    env = _make_env()
    msgs = [_make_msg(i, f"历史消息 {i}", "in" if i % 2 else "out", "wx_alice" if i % 2 else "self") for i in range(1, 31)]
    _, ids, views = _render_rows(env, msgs, True, True)
    summaries = [_make_summary(1, "运营大群", "group", "group", msgs[-1])]
    html = env.get_template("messages.html").render(
        **_base_ctx(), tenant_id=7, can_send=True, readonly_reason="",
        conversation_summaries=summaries, selected_conversation_id=1,
        selected_chatroom=None, selected_total=30, has_more_messages=False,
        messages=msgs, message_identities=ids, message_views=views,
    )

    state = {"fail_count": 0, "new_batch": [], "revoke_posts": 0}
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce", color_scheme="dark")

    def serve(route):
        url = urlsplit(route.request.url)
        if url.path.startswith("/static/"):
            asset = ROOT / "app" / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=str(asset))
                return
        if url.path == "/messages":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if url.path == "/messages/capabilities":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "capabilities": {"quote": True, "mention": True, "revoke": True}
            }))
            return
        if url.path == "/messages/revoke":
            state["revoke_posts"] += 1
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "notice": "已撤回"}))
            return
        if url.path == "/messages/conversations":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"conversations": []}))
            return
        if url.path == "/messages/history":
            if state["fail_count"] > 0:
                state["fail_count"] -= 1
                route.fulfill(status=500, content_type="application/json", body=json.dumps({"detail": "网络异常"}))
                return
            batch = state["new_batch"]
            state["new_batch"] = []
            if batch:
                bhtml, _, _ = _render_rows(env, batch, True, True)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"html": bhtml, "updates_html": "", "removed_ids": [], "has_more": False}))
            else:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"html": "", "updates_html": "", "removed_ids": [], "has_more": False}))
            return
        route.fulfill(status=200, content_type="application/json", body="{}")

    context.route("http://fulcrum.test/**", serve)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto("http://fulcrum.test/messages")
        # 悬停气泡触发侧边操作条，撤回强制弹 appDialog.confirm 且默认聚焦取消
        own_row = page.locator('.wechat-message-row[data-own="1"]').last
        own_row.hover()
        revoke_btn = own_row.locator('[data-quick-action="revoke"]')
        expect(revoke_btn).to_be_visible()
        revoke_btn.click()
        dialog = page.locator("dialog.app-dialog")
        expect(dialog).to_be_visible()
        assert dialog.get_attribute("data-tone") == "danger"
        expect(dialog.locator('[data-role="cancel"]')).to_be_focused()
        dialog.locator('[data-role="cancel"]').click()
        assert state["revoke_posts"] == 0
        # 确认撤回才真正提交
        own_row.hover()
        revoke_btn.click()
        dialog.locator('[data-role="confirm"]').click()
        page.wait_for_timeout(120)
        assert state["revoke_posts"] == 1

        # 距底 >= 180px 来新消息浮现「2 条新消息 ↓」不强拽回底
        thread_body = page.locator("#wechat-thread-body")
        thread_body.evaluate("el => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')); }")
        state["new_batch"] = [_make_msg(31, "新消息1", "in"), _make_msg(32, "新消息2", "in")]
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        pill = page.locator("#msg-new-pill")
        expect(pill).to_be_visible()
        expect(pill).to_contain_text("2 条新消息")
        assert thread_body.evaluate("el => el.scrollTop") < 50

        # 连续 3 次失败显示断网提示条，点重试恢复后自动隐藏
        state["fail_count"] = 3
        for _ in range(3):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_timeout(80)
        expect(page.locator("#msg-conn-banner")).to_be_visible()
        page.locator("#msg-conn-retry").click()
        expect(page.locator("#msg-conn-banner")).to_be_hidden()

        # 移动端 390px 主从双屏切换
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator("#msg-center")).to_have_class(pytest.importorskip("re").compile("is-thread-open"))
        back_btn = page.locator("#msg-back-btn")
        expect(back_btn).to_be_visible()
        assert back_btn.bounding_box()["height"] >= 44
        back_btn.click()
        expect(page.locator("#msg-center")).not_to_have_class(pytest.importorskip("re").compile("is-thread-open"))
        expect(page.locator(".wechat-conversation-list")).to_be_visible()
        _assert_no_overflow(page, "m2b-dark")
        assert not errors
    finally:
        context.close()

    # 只读 / 订阅到期态：隐藏发送框与快捷操作栏，展示续费链接
    ro_html = env.get_template("messages.html").render(
        **_base_ctx(role="readonly"), tenant_id=7, can_send=False,
        readonly_reason="当前订阅已到期，暂不可发送消息",
        conversation_summaries=summaries, selected_conversation_id=1,
        selected_chatroom=None, selected_total=30, has_more_messages=False,
        messages=msgs[:2], message_identities=ids, message_views=views,
    )
    rctx = browser.new_context(viewport={"width": 1280, "height": 800})
    rctx.route("http://fulcrum.test/**", lambda r: r.fulfill(path=str(ROOT / "app" / urlsplit(r.request.url).path.lstrip("/"))) if urlsplit(r.request.url).path.startswith("/static/") else r.fulfill(status=200, content_type="text/html; charset=utf-8", body=ro_html))
    rpage = rctx.new_page()
    try:
        rpage.goto("http://fulcrum.test/messages")
        expect(rpage.locator("#wechat-composer")).to_be_hidden()
        expect(rpage.locator("#msg-readonly-bar")).to_be_visible()
        expect(rpage.locator("#msg-readonly-renew")).to_be_visible()
        assert rpage.locator(".msg-quick-actions").count() == 0
    finally:
        rctx.close()
