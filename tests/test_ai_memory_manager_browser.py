"""AI 助手 → 记忆管理工作台浏览器回归（4-Tab、防竞态、搜词分页、单条删除焦点接续、手动整理、全状态与三视口）。"""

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
    return Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())


def _base_ctx(tab="memories", role="tenant_admin", memory_count=2, memory_view=None, subscription_readonly=False):
    return {
        "request": SimpleNamespace(url=SimpleNamespace(path="/tenant/ai", query=f"tab={tab}"), query_params={"tab": tab}, state=SimpleNamespace(project_info=None)),
        "page_title": "AI 助手",
        "page_title_class": "",
        "nav_items": [{"label": "AI 助手", "href": "/tenant/ai", "active": True}],
        "section_nav_items": [],
        "current_user": SimpleNamespace(display_name="管理员", role=role),
        "csrf_token": "test-csrf",
        "format_time": lambda value: str(value or "-"),
        "notice": "",
        "notice_tone": "",
        "active_tab": tab,
        "can_manage_users": role == "tenant_admin",
        "subscription_readonly": subscription_readonly,
        "show_onboarding": False,
        "setting": SimpleNamespace(enabled=True, chat_enabled=True, vision_enabled=False, image_enabled=False,
                                   provider_id=1, model="gpt-4o", vision_provider_id="", vision_model="",
                                   image_provider_id="", image_model="", image_daily_limit=20, daily_limit=500, persona=""),
        "ready": True,
        "used_today": 10,
        "default_persona": "友好助手",
        "ai_catalog": [],
        "provider_rows": [{"id": 1, "name": "OpenAI"}],
        "decision_rows": [],
        "memory_count": memory_count,
        "memory_view": memory_view,
    }


def _sample_view(items=None):
    banks = [
        {"bank_id": "t7-g1", "kind": "group", "kind_label": "群聊", "display_name": "产品讨论群", "fact_count": 3, "updated_at": "2026-12-27", "updated_label": "今天 09:15"},
        {"bank_id": "t7-g2", "kind": "group", "kind_label": "群聊", "display_name": "售后支持群", "fact_count": 2, "updated_at": "2026-12-26", "updated_label": "昨天 18:00"},
        {"bank_id": "t7-dm1", "kind": "dm", "kind_label": "私聊", "display_name": "张伟 · 私聊记忆", "fact_count": 1, "updated_at": "2026-12-25", "updated_label": "2 天前"},
    ]
    first_items = items if items is not None else [
        {"id": "m1", "text": "「张伟」偏好不吃香菜，订餐时注意避开", "fact_type_label": "偏好", "time_label": "2026-12-26 14:20"},
        {"id": "m2", "text": "「李娜」每周五主持产品周会", "fact_type_label": "事实", "time_label": "2026-12-25 10:00"},
    ]
    return {
        "configured": True,
        "available": True,
        "banks": banks,
        "has_both_kinds": True,
        "selected_bank_id": "t7-g1",
        "selected_bank": banks[0],
        "items": first_items,
        "total": 3,
        "has_more": True,
        "page_size": 2,
        "last_dream": {"executed_at": "2026-12-27 03:00", "trigger_label": "自动", "pruned": 2, "promoted": 1, "scanned": 12, "summary_text": "上次整理 今天 03:00（自动）· 精简 2 条"},
    }


def _open(browser, routes, url_path="/tenant/ai?tab=memories", color_scheme="light"):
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
    page.goto(f"http://fulcrum.test{url_path}")
    return context, page, errors


def _assert_no_overflow(page, label=""):
    for width, height in ((1440, 900), (1024, 768), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (label, width)


def test_memory_manager_4tab_redirect_race_search_pagination_delete_consolidate(browser):
    env = _make_env()
    # 1. 能力配置 Tab：无重复清空表单，仅保留极简导流链接 + 4 Tab
    cap_html = env.get_template("tenant_ai.html").render(**_base_ctx(tab="capabilities", memory_count=3))
    assert "clear_memory" not in cap_html
    assert "前往记忆管理" in cap_html
    cctx, cpage, cerrs = _open(browser, {"/tenant/ai": cap_html}, "/tenant/ai?tab=capabilities")
    try:
        expect(cpage.locator(".ai-subtab")).to_have_count(4)
        expect(cpage.locator("[data-mem-tab-count]")).to_have_text("3")
        _assert_no_overflow(cpage, "ai-4tab-cap")
        assert not cerrs
    finally:
        cctx.close()

    # 2. 记忆管理 Tab：搜库、分类、切库防竞态、搜索防抖、分页去重、删除回滚与焦点接续、手动整理
    mem_html = env.get_template("tenant_ai.html").render(**_base_ctx(tab="memories", memory_count=3, memory_view=_sample_view()))
    state = {"delete_fail": True, "consolidate_calls": 0}

    def items_handler(route, url):
        qs = parse_qs(url.query)
        bid = qs.get("bank_id", ["t7-g1"])[0]
        q = qs.get("q", [""])[0]
        offset = int(qs.get("offset", ["0"])[0])
        if bid == "t7-g2":
            time.sleep(0.3)
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "bank_id": "t7-g2", "total": 2, "matched": 2, "offset": 0, "limit": 2, "has_more": False,
                "items": [{"id": "g2-1", "text": "售后群记忆内容", "fact_type_label": "事实", "time_label": "2026-12-26 10:00"}],
                "last_dream": None,
            }))
            return
        if bid == "t7-dm1":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "bank_id": "t7-dm1", "total": 1, "matched": 1, "offset": 0, "limit": 2, "has_more": False,
                "items": [{"id": "dm-1", "text": "张伟私聊偏爱下午沟通", "fact_type_label": "偏好", "time_label": "2026-12-25 11:00"}],
                "last_dream": None,
            }))
            return
        if q == "香菜":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "bank_id": "t7-g1", "total": 3, "matched": 1, "offset": 0, "limit": 2, "has_more": False,
                "items": [{"id": "m1", "text": "「张伟」偏好不吃香菜，订餐时注意避开", "fact_type_label": "偏好", "time_label": "2026-12-26 14:20"}],
            }))
            return
        if q == "不存在的词":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "bank_id": "t7-g1", "total": 3, "matched": 0, "offset": 0, "limit": 2, "has_more": False, "items": [],
            }))
            return
        if offset >= 2:
            # 故意包含重复 m2 验证前端按 memory_id 去重
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "bank_id": "t7-g1", "total": 3, "matched": 3, "offset": 2, "limit": 2, "has_more": False,
                "items": [
                    {"id": "m2", "text": "重复条目", "fact_type_label": "事实", "time_label": ""},
                    {"id": "m3", "text": "第三条记忆：喜欢蓝白配色", "fact_type_label": "偏好", "time_label": "2026-12-24 09:00"},
                ],
            }))
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "ok": True, "bank_id": "t7-g1", "total": 3, "matched": 3, "offset": 0, "limit": 2, "has_more": True,
            "items": [
                {"id": "m1", "text": "「张伟」偏好不吃香菜，订餐时注意避开", "fact_type_label": "偏好", "time_label": "2026-12-26 14:20"},
                {"id": "m2", "text": "「李娜」每周五主持产品周会", "fact_type_label": "事实", "time_label": "2026-12-25 10:00"},
            ],
        }))

    def delete_handler(route, _url):
        if state["delete_fail"]:
            route.fulfill(status=502, content_type="application/json", body=json.dumps({
                "ok": False, "notice": "删除失败：记忆服务暂时不可用"
            }))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "memory_id": "m1", "already_deleted": False, "notice": "已删除该条记忆"
            }))

    def consolidate_handler(route, _url):
        state["consolidate_calls"] += 1
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "ok": True, "pruned": 1, "promoted": 0, "scanned": 3, "notice": "记忆整理完成：合并/清理 1 条重复内容",
            "last_dream": {"summary_text": "上次整理 刚刚（手动）· 精简 1 条"},
        }))

    ctx, page, errs = _open(browser, {
        "/tenant/ai": mem_html,
        "/tenant/ai/memories/items": items_handler,
        "/tenant/ai/memories/items/delete": delete_handler,
        "/tenant/ai/memories/consolidate": consolidate_handler,
    }, "/tenant/ai?tab=memories")
    try:
        # 左栏搜索零命中保留右栏当前库
        page.locator("#mem-bank-search").fill("无此群")
        expect(page.locator("#mem-bank-empty")).to_be_visible()
        expect(page.locator("#mem-detail-title")).to_have_text("产品讨论群")
        page.locator("#mem-bank-search").press("Escape")
        expect(page.locator("#mem-bank-empty")).to_be_hidden()

        # 左栏类型过滤
        page.locator('[data-mem-kind-filter="dm"]').click()
        expect(page.locator("[data-mem-bank-li]:visible")).to_have_count(1)
        page.locator('[data-mem-kind-filter="all"]').click()
        expect(page.locator("[data-mem-bank-li]:visible")).to_have_count(3)

        # 加载更多去重
        page.locator("#mem-load-more-btn").click()
        expect(page.locator("[data-memory-id]")).to_have_count(3)

        # 单条删除：失败回滚不假删 -> 成功淡出 + 扣减左右计数 + 焦点接续到下一条删除钮
        first_del = page.locator('[data-memory-id="m1"] [data-mem-delete]')
        first_del.click()
        dlg = page.locator("dialog.app-dialog")
        expect(dlg).to_be_visible()
        assert dlg.get_attribute("data-tone") == "danger"
        expect(dlg.locator('[data-role="cancel"]')).to_be_focused()
        dlg.locator('[data-role="confirm"]').click()
        expect(page.locator(".app-toast-danger")).to_contain_text("暂时不可用")
        expect(page.locator('[data-memory-id="m1"]')).to_be_visible()

        state["delete_fail"] = False
        first_del.click()
        dlg.locator('[data-role="confirm"]').click()
        expect(page.locator('[data-memory-id="m1"]')).to_have_count(0)
        expect(page.locator("#mem-detail-count")).to_have_text("2")
        expect(page.locator('[data-bank-id="t7-g1"] [data-bank-badge]')).to_have_text("2")
        expect(page.locator('[data-memory-id="m2"] [data-mem-delete]')).to_be_focused()

        # 右栏搜索无结果态区分
        page.locator("#mem-entry-search").fill("不存在的词")
        expect(page.locator("#mem-entry-empty")).to_contain_text("没有找到包含「不存在的词」的记忆")
        page.locator("#mem-entry-reset").click()
        expect(page.locator("[data-memory-id]")).to_have_count(2)

        # 手动整理去噪
        page.locator("#mem-consolidate-btn").click()
        expect(page.locator("#mem-dream-summary")).to_contain_text("刚刚（手动）")
        assert state["consolidate_calls"] == 1

        # 切库防竞态：慢 g2 -> 快 dm1，最终停留在 dm1
        page.locator('[data-bank-id="t7-g2"]').click()
        page.locator('[data-bank-id="t7-dm1"]').click()
        expect(page.locator("#mem-detail-title")).to_have_text("张伟 · 私聊记忆")
        page.wait_for_timeout(400)
        expect(page.locator("#mem-detail-title")).to_have_text("张伟 · 私聊记忆")
        expect(page.locator('[data-memory-id="dm-1"]')).to_be_visible()

        _assert_no_overflow(page, "mem-light")
        assert not errs
    finally:
        ctx.close()


def test_memory_manager_disconnected_empty_readonly_and_dark(browser):
    env = _make_env()
    # S1 断连空态
    s1_html = env.get_template("tenant_ai.html").render(
        **_base_ctx(tab="memories", memory_count=None, memory_view={"configured": True, "available": False, "banks": []})
    )
    ctx1, p1, e1 = _open(browser, {"/tenant/ai": s1_html}, color_scheme="dark")
    try:
        expect(p1.locator(".mem-empty-card")).to_contain_text("长期记忆服务暂不可用")
        assert p1.locator(".mem-danger-disclosure").count() == 0
        _assert_no_overflow(p1, "mem-s1-dark")
        assert not e1
    finally:
        ctx1.close()

    # S2 0库引导态
    s2_html = env.get_template("tenant_ai.html").render(
        **_base_ctx(tab="memories", memory_count=0, memory_view={"configured": True, "available": True, "banks": []})
    )
    ctx2, p2, e2 = _open(browser, {"/tenant/ai": s2_html})
    try:
        expect(p2.locator(".mem-empty-card")).to_contain_text("还没有积累长期记忆")
        assert p2.locator(".mem-danger-disclosure").count() == 0
        assert not e2
    finally:
        ctx2.close()

    # S7/S8 只读态（隐藏删除、手动整理、底部清空全部）
    ro_html = env.get_template("tenant_ai.html").render(
        **_base_ctx(tab="memories", role="readonly", subscription_readonly=True, memory_count=3, memory_view=_sample_view())
    )
    ctx3, p3, e3 = _open(browser, {"/tenant/ai": ro_html}, color_scheme="dark")
    try:
        assert p3.locator("[data-mem-delete]").count() == 0
        assert p3.locator("#mem-consolidate-btn").count() == 0
        assert p3.locator(".mem-danger-disclosure").count() == 0
        _assert_no_overflow(p3, "mem-ro-dark")
        assert not e3
    finally:
        ctx3.close()
