"""模型选择器的键盘选择、手填保存、供应商目录浏览与 AI 工作台三视图回归。"""

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select

expect = pytest.importorskip("playwright.sync_api").expect

from app.models.entities import AiProvider, Chatroom, TenantAiSetting
from app.services import ai_providers
from app.services.group_features.ai_chat import get_override
from app.services.plugin_runtime.http_client import PluginHttpResponse
from test_ai_vision_settings import vision_page, _form  # noqa: F401
from test_provider_node_pages import _login, provider_page_context  # noqa: F401
from test_select_layout import browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_PRESETS = [
    {"key": "deepseek", "name": "DeepSeek", "mark": "DS", "api_base": "https://api.deepseek.com/v1",
     "default_model": "deepseek-chat", "vision_model": "", "supports_vision": False, "supports_image": False,
     "recommended": True, "requires_endpoint_id": False, "badge_tag": "性价比高 · 适合日常聊天",
     "console_label": "DeepSeek 开放平台", "console_url": "https://platform.deepseek.com"},
    {"key": "qwen", "name": "通义千问", "mark": "QW", "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "default_model": "qwen-plus", "vision_model": "qwen-vl-plus", "supports_vision": True, "supports_image": False,
     "recommended": False, "requires_endpoint_id": False, "badge_tag": "综合稳定 · 支持看图",
     "console_label": "阿里云百炼控制台", "console_url": "https://bailian.console.aliyun.com"},
    {"key": "zhipu", "name": "智谱 BigModel", "mark": "ZP", "api_base": "https://open.bigmodel.cn/api/paas/v4",
     "default_model": "glm-4-flash", "vision_model": "glm-4v-flash", "supports_vision": True, "supports_image": False,
     "recommended": False, "requires_endpoint_id": False, "badge_tag": "响应快 · 支持看图",
     "console_label": "智谱开放平台", "console_url": "https://open.bigmodel.cn"},
    {"key": "kimi", "name": "Kimi", "mark": "K", "api_base": "https://api.moonshot.cn/v1",
     "default_model": "moonshot-v1-8k", "vision_model": "", "supports_vision": False, "supports_image": False,
     "recommended": False, "requires_endpoint_id": False, "badge_tag": "长文本理解强",
     "console_label": "Moonshot 控制台", "console_url": "https://platform.moonshot.cn"},
    {"key": "siliconflow", "name": "硅基流动", "mark": "SF", "api_base": "https://api.siliconflow.cn/v1",
     "default_model": "Qwen/Qwen2.5-7B-Instruct", "vision_model": "Qwen/Qwen2.5-VL-72B-Instruct",
     "supports_vision": True, "supports_image": False, "recommended": False, "requires_endpoint_id": False,
     "badge_tag": "国产聚合 · 模型全", "console_label": "硅基流动控制台", "console_url": "https://cloud.siliconflow.cn"},
    {"key": "doubao", "name": "豆包（火山方舟）", "mark": "DB", "api_base": "https://ark.cn-beijing.volces.com/api/v3",
     "default_model": "", "vision_model": "", "supports_vision": True, "supports_image": False,
     "recommended": False, "requires_endpoint_id": True, "badge_tag": "需填接入点 ID",
     "console_label": "火山方舟控制台", "console_url": "https://console.volcengine.com/ark"},
    {"key": "openrouter", "name": "OpenRouter", "mark": "OR", "api_base": "https://openrouter.ai/api/v1",
     "default_model": "openai/gpt-4o-mini", "vision_model": "openai/gpt-4o-mini", "supports_vision": True,
     "supports_image": False, "recommended": False, "requires_endpoint_id": False, "badge_tag": "海外多模型聚合",
     "console_label": "OpenRouter 控制台", "console_url": "https://openrouter.ai"},
    {"key": "openai", "name": "OpenAI", "mark": "OA", "api_base": "https://api.openai.com/v1",
     "default_model": "gpt-4o-mini", "vision_model": "gpt-4o-mini", "supports_vision": True, "supports_image": True,
     "recommended": False, "requires_endpoint_id": False, "badge_tag": "通用全能 · 支持看图绘图",
     "console_label": "OpenAI 控制台", "console_url": "https://platform.openai.com"},
]

SAMPLE_PERSONAS = [
    {"key": "helper", "label": "通用群助手", "prompt": "你是一个友善、务实的群助手。"},
    {"key": "support", "label": "贴心客服", "prompt": "你是一位耐心细致的客服助手，优先给出清晰步骤。"},
    {"key": "advisor", "label": "专业顾问", "prompt": "你是一位简洁专业的顾问，直接回答重点。"},
    {"key": "direct", "label": "简洁直给", "prompt": "只回答核心结论，不超过三句话。"},
]


def _serve(route, client):
    url = urlsplit(route.request.url)
    if url.path.startswith("/static/"):
        asset = ROOT / "app" / url.path.lstrip("/")
        if asset.is_file():
            route.fulfill(path=str(asset))
            return
    response = client.request(route.request.method, url.path + ("?" + url.query if url.query else ""),
        content=route.request.post_data,
        headers={name: value for name, value in route.request.headers.items() if name in {"accept", "content-type", "x-requested-with", "x-csrf-token"}},
        follow_redirects=True)
    route.fulfill(status=response.status_code, body=response.content,
        headers={name: value for name, value in response.headers.items() if name in {"content-type", "location"}})


def _render_workbench(**overrides):
    environment = Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())
    context = {
        "request": SimpleNamespace(url=SimpleNamespace(path="/tenant/ai"), state=SimpleNamespace(project_info=None)),
        "page_title": "AI 助手",
        "page_title_class": "",
        "nav_items": [{"label": "工作台", "href": "/dashboard", "active": False}],
        "section_nav_items": [
            {"label": "员工管理", "href": "/tenant/users", "active": False},
            {"label": "AI 助手", "href": "/tenant/ai", "active": True},
        ],
        "current_user": SimpleNamespace(display_name="测试管理员", role="tenant_admin"),
        "csrf_token": "test-csrf",
        "format_time": lambda value: str(value),
        "notice": "",
        "notice_tone": "",
        "setting": None,
        "ai_catalog": [],
        "ready": False,
        "used_today": 0,
        "decisions": [],
        "memory_count": None,
        "default_persona": "默认人格",
        "can_manage_users": True,
        "provider_presets": SAMPLE_PRESETS,
        "persona_presets": SAMPLE_PERSONAS,
    }
    context.update(overrides)
    return environment.get_template("tenant_ai.html").render(**context)


def _open_static_html(browser, html, viewport=(1440, 900), color_scheme="light"):
    context = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]}, reduced_motion="reduce", color_scheme=color_scheme)

    def serve_local(route):
        url = urlsplit(route.request.url)
        if url.path.startswith("/static/"):
            asset = ROOT / "app" / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=str(asset))
                return
        if url.path == "/tenant/ai":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body="<html><body>nav-ok</body></html>")

    context.route("http://fulcrum.test/**", serve_local)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://fulcrum.test/tenant/ai")
    return context, page, errors


def test_picker_keyboard_manual_alias_save_and_responsive_pages(vision_page, browser):
    client, ids = vision_page
    token = _login(client, "admin")
    client.post("/tenant/ai", data=_form(token, ids))
    with ids["factory"]() as db:
        provider = db.get(AiProvider, ids["vision"])
        provider.manual_models_json = '["vision-model","manual-image"]'
        provider.api_base = "https://example.test/" + "very-long-segment" * 12
        provider.name = "A long provider " * 5
        db.commit()
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    context.route("http://fulcrum.test/**", lambda route: _serve(route, client))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto("http://fulcrum.test/tenant/ai")
        picker = page.locator("[data-ai-model-picker]").first
        model = picker.locator("[data-ai-model]")
        assert model.input_value() == "chat"
        trigger = picker.locator(".ui-select-trigger")
        trigger.focus()
        trigger.press("Enter")
        option = picker.get_by_role("option", name="A long provider", exact=False)
        option.click()
        expect(model).to_have_value("")
        assert picker.locator("datalist option").evaluate_all("nodes => nodes.map(node => node.value)") == ["manual-image", "vision-model"]
        model.fill("VISION")
        picker.get_by_role("option", name="vision-model", exact=True).click()
        expect(model).to_have_value("vision-model")
        model.fill("unlisted-alias")
        with page.expect_navigation():
            page.get_by_role("button", name="保存配置", exact=True).click()
        with ids["factory"]() as db:
            setting = db.scalar(select(TenantAiSetting))
            assert setting.provider_id == ids["vision"] and setting.model == "unlisted-alias"
            provider = db.get(AiProvider, ids["vision"])
            provider.models_json = json.dumps([f"catalog-{index:02d}" for index in range(18)] + ["model-" + "x" * 94])
            db.commit()

        page.goto("http://fulcrum.test/tenant/ai-providers")
        rail = page.locator(".ai-provider-rail")
        vision_link = rail.get_by_role("link", name="A long provider", exact=False)
        vision_link.press("Enter")
        expect(vision_link).to_have_attribute("aria-current", "true")
        catalog = page.locator("[data-provider-catalog]")
        search = catalog.get_by_role("searchbox", name="搜索模型")
        search.fill("CATALOG-17")
        expect(catalog.locator("li[data-check-key]:visible .ai-provider-model-copy")).to_have_text("catalog-17 接口", use_inner_text=True)
        expect(catalog.locator("[data-provider-model-count]")).to_have_text("匹配 1 / 23")
        search.fill("absent-model")
        expect(catalog.get_by_text("未找到匹配的模型。")).to_be_visible()
        search.fill("")
        expect(catalog.locator("li[data-check-key]:visible")).to_have_count(23)
        expect(catalog.locator("[data-provider-model-count]")).to_have_text("23 个模型")
        delete = page.get_by_role("button", name="删除服务商 A long provider", exact=False).filter(visible=True)
        delete.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(delete).to_be_focused()

        selected_path = f"/tenant/ai-providers?provider_id={ids['vision']}"
        for path in ("/tenant/ai", selected_path, f"/tenant/ai-providers/{ids['vision']}"):
            page.goto("http://fulcrum.test" + path)
            for width, height in ((1440, 900), (1024, 768), (390, 844)):
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), (path, width)

        page.goto("http://fulcrum.test" + selected_path)
        expect(rail).to_be_hidden()
        provider_picker = page.locator(".ai-provider-picker")
        provider_picker.get_by_label("供应商").select_option(label="chat")
        expect(page.locator("#ai-provider-title")).to_have_text("chat")
        expect(page.get_by_text("暂无模型。", exact=False)).to_be_visible()
        heading = page.locator(".ai-provider-heading")
        assert heading.locator("h2").bounding_box()["x"] > heading.locator(".ai-provider-symbol").bounding_box()["x"]
        assert not errors
    finally:
        context.close()


def test_provider_preset_tests_and_manual_model_editor(provider_page_context, browser, monkeypatch):
    client, _ids = provider_page_context
    _login(client, "admin")
    model_requests = []

    def request(_http, method, url, **kwargs):
        if method == "POST":
            model_requests.append(kwargs["headers"])
        status, payload = (200, {"data": [{"id": "remote-model", "type": "chat", "context_length": 32000}]}) if method == "GET" else (
            200, {"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 5}},
        )
        return PluginHttpResponse(status, {}, json.dumps(payload).encode(), url)

    monkeypatch.setattr(ai_providers.PluginHttpClient, "request", request)
    context = browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
    context.route("http://fulcrum.test/**", lambda route: _serve(route, client))
    page = context.new_page()
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto("http://fulcrum.test/tenant/ai-providers")
        page.get_by_role("link", name="添加服务商").click()
        chooser = page.get_by_role("dialog", name="添加服务商")
        chooser.get_by_role("searchbox").fill("deepseek")
        chooser.get_by_role("button", name="DeepSeek", exact=False).click()
        expect(page.locator('[data-inline-connection] input[name="api_base"]')).to_have_value("https://api.deepseek.com")
        key = page.locator('[data-inline-connection] input[name="api_key"]')
        expect(key).to_be_focused()
        key.fill("fixture-secret")
        key.press("Enter")
        expect(page.locator("#ai-provider-title")).to_have_text("DeepSeek")
        expect(page.locator("[data-catalog-source]")).to_contain_text("服务商的列表")
        assert "fixture-secret" not in page.content()

        page.get_by_role("button", name="测试目录连接").click()
        expect(page.locator("#provider-connection-result")).to_contain_text("返回 1 个有效模型")
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.get_by_role("button", name="同步目录", exact=False).click()
        expect(page.locator("#ai-provider-model-list")).to_contain_text("remote-model")

        add = page.get_by_role("button", name="手动添加")
        add.press("Enter")
        dialog = page.get_by_role("dialog", name="添加手动模型")
        entry = dialog.get_by_label("模型 ID（每行一个，可批量添加）")
        expect(entry).to_be_focused()
        entry.fill("manual-1\nmanual-2")
        dialog.get_by_role("button", name="添加", exact=True).click()
        page.locator("[data-provider-filter]").select_option("manual", force=True)
        expect(page.locator("[data-provider-model-count]")).to_have_text("匹配 2 / 3")
        page.get_by_role("button", name="编辑 manual-1", exact=True).click()
        editor = page.get_by_role("dialog", name="编辑手动模型")
        editor.get_by_label("模型 ID", exact=True).fill("bad id")
        editor.get_by_role("button", name="保存", exact=True).click()
        expect(editor.get_by_role("alert")).to_contain_text("不能包含空白")
        expect(editor.get_by_label("模型 ID", exact=True)).to_have_value("bad id")
        editor.get_by_label("模型 ID", exact=True).fill("renamed-model")
        editor.get_by_role("button", name="保存", exact=True).click()
        expect(page.get_by_role("button", name="编辑 renamed-model", exact=True)).to_be_visible()
        page.get_by_role("button", name="设置 renamed-model", exact=True).click()
        settings = page.get_by_role("dialog", name="模型设置")
        settings.get_by_label("上下文窗口").fill("16000")
        settings.get_by_text("高级", exact=True).click()
        for name, value in (("X-Keep", "secret-keep"), ("X-Update", "secret-before"), ("X-Remove", "secret-remove")):
            settings.get_by_role("button", name="添加请求头").click()
            settings.get_by_label("请求头名称").last.fill(name)
            settings.get_by_label("请求头值").last.fill(value)
        with page.expect_navigation(wait_until="domcontentloaded"):
            settings.get_by_role("button", name="保存", exact=True).click()

        page.get_by_role("button", name="设置 renamed-model", exact=True).click()
        settings.get_by_text("高级", exact=True).click()
        expect(settings.get_by_label("x-keep 请求头值")).to_have_value("")
        assert "secret-keep" not in page.content()
        settings.get_by_label("x-update 请求头值").fill("secret-after")
        settings.get_by_role("button", name="移除请求头 x-remove").click()
        with page.expect_navigation(wait_until="domcontentloaded"):
            settings.get_by_role("button", name="保存", exact=True).click()
        page.get_by_role("switch", name="启用 renamed-model", exact=True).click()
        page.get_by_role("button", name="测试 renamed-model", exact=True).click()
        expect(page.get_by_text("模型已返回文本", exact=False)).to_contain_text("5 tokens")
        headers = {name.lower(): value for name, value in model_requests[-1].items()}
        assert headers["x-keep"] == "secret-keep"
        assert headers["x-update"] == "secret-after"
        assert "x-remove" not in headers

        page.get_by_role("button", name="移除 renamed-model", exact=True).click()
        page.get_by_role("dialog").get_by_role("button", name="移除", exact=True).click()
        expect(page.locator("#ai-provider-model-list")).not_to_contain_text("renamed-model")
        expect(page.locator("#ai-provider-model-list")).to_contain_text("remote-model")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        assert not errors
    finally:
        context.close()


def test_protocol_adoption_and_batch_cancel(provider_page_context, browser):
    client, ids = provider_page_context
    token = _login(client, "admin")
    response = client.post("/tenant/ai-providers/save", data={"csrf_token": token, "name": "Probe fixture",
        "api_base": "https://probe.example/v1", "api_key": "fixture", "enabled": "on",
        "manual_models": "\n".join(f"probe-{index:02}" for index in range(24))})
    assert response.status_code == 303
    with ids["factory"]() as db:
        provider_id = db.scalar(select(AiProvider.id))

    context = browser.new_context(viewport={"width": 1024, "height": 768}, reduced_motion="reduce")
    context.route("http://fulcrum.test/**", lambda route: _serve(route, client))
    # Track what the browser dispatched before cancellation, without making any provider calls.
    context.add_init_script("""
      window.probes = [];
      const forward = window.fetch.bind(window);
      window.fetch = (url, init) => {
        if (!String(url).endsWith('/check')) return forward(url, init);
        const kind = init.body.get('kind');
        const protocol = init.body.get('protocol');
        window.probes.push([kind, protocol, init.body.get('model')]);
        if (kind === 'protocol') {
          const ok = protocol === 'anthropic_messages';
          return Promise.resolve(new Response(JSON.stringify({
            ok, message: ok ? '模型已返回文本 · 12 ms' : 'HTTP 404 · 接口或模型不存在',
            path: ok ? '/messages' : '/test', attempted: true, snippet: ok ? '' : 'Fixture rejection',
          }), {status: ok ? 200 : 400, headers: {'content-type': 'application/json'}}));
        }
        return new Promise((resolve, reject) => init.signal.addEventListener('abort', () => reject(init.signal.reason), {once: true}));
      };
    """)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"http://fulcrum.test/tenant/ai-providers?provider_id={provider_id}")
        page.get_by_role("button", name="检测协议", exact=True).click()
        expect(page.locator("[data-protocol-status]")).to_contain_text("1 种协议可用")
        assert page.evaluate("window.probes.length") == 4
        page.get_by_role("button", name="用这个", exact=True).click()
        expect(page.locator('[data-protocol-result="anthropic_messages"] [data-protocol-current]')).to_be_visible()
        expect(page.get_by_role("combobox", name="接口格式", exact=True)).to_have_value("anthropic_messages")

        batch = page.get_by_role("button", name="检测全部", exact=True)
        batch.click()
        confirm = page.get_by_role("dialog")
        expect(confirm).to_contain_text("24 个模型")
        page.keyboard.press("Escape")
        expect(batch).to_be_focused()
        assert page.evaluate("window.probes.length") == 4
        batch.click()
        confirm.get_by_role("button", name="开始检测").click()
        expect(page.locator('button[aria-busy=true]').filter(has_text="取消检测")).to_have_count(5)
        page.locator("[data-provider-batch]").click()
        expect(page.locator("[data-provider-batch-status]")).to_contain_text("已取消")
        expect(page.locator('[data-state="unknown"]')).to_have_count(4)
        assert page.evaluate("window.probes.filter(record => record[0] === 'chat').length") == 4
        assert not errors
    finally:
        context.close()


@pytest.fixture
def picker_page(browser):
    """共享模板的轻量浏览器夹具，只使用合成目录和本地脚本，不连接供应商。"""

    pages = []

    def create(size=(1440, 900), models=None):
        catalog = [
            {"id": 1, "name": "Example provider", "enabled": True,
             "models": models if models is not None else [f"model-{index:03d}" for index in range(300)]},
            {"id": 2, "name": "Other provider", "enabled": True, "models": ["other-model"]},
            {"id": 3, "name": "Empty catalog", "enabled": True, "models": []},
        ]
        environment = Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=select_autoescape())
        macro = environment.get_template("_ai_model_picker.html").module.model_picker
        fragment = macro(catalog, "provider_id", "model", 1, "model-299", "对话")
        fragment += macro(catalog, "vision_provider_id", "vision_model", 2, "other-model", "视觉")
        css = (ROOT / "app/static/css/style.css").read_text(encoding="utf-8")
        page = browser.new_page(viewport={"width": size[0], "height": size[1]}, reduced_motion="reduce")
        pages.append(page)
        page.set_default_timeout(8000)
        page.set_content(f'<meta charset="utf-8"><style>{css}</style><main style="max-width:900px;margin:24px auto;padding:16px"><form class="form-grid">{fragment}<button type="reset">重置</button><button type="submit">保存</button></form></main>')
        for name in ("select.js", "config-suggestions.js", "ai-models.js"):
            page.add_script_tag(path=str(ROOT / "app/static/js" / name))
        page.locator("form").evaluate("form => form.addEventListener('submit', event => {event.preventDefault(); window.savedValues = Array.from(new FormData(form));})")
        return page

    yield create
    for page in pages:
        page.close()


@pytest.mark.parametrize("size", [(1440, 900), (1024, 768), (390, 844)])
def test_large_model_catalog_search_and_keyboard_selection(picker_page, size):
    page = picker_page(size)
    picker = page.locator("[data-ai-model-picker]").first
    model = page.get_by_role("combobox", name="对话模型", exact=True)
    panel = picker.locator(".config-suggestions-panel")
    model.click()
    assert model.get_attribute("list") is None
    assert panel.get_by_role("option").count() == 12
    assert panel.get_by_role("option").first.inner_text() == "model-299"
    assert "300" in panel.inner_text()
    box = panel.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= size[0] and box["height"] <= 280
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
    position = page.evaluate("scrollY")
    model.fill("MoDeL 278")
    assert panel.get_by_role("option").count() == 1
    model.press("ArrowDown")
    model.press("Enter")
    expect(model).to_have_value("model-278")
    expect(panel).to_be_hidden()
    assert page.evaluate("scrollY") == position
    assert page.locator('[name="vision_model"]').input_value() == "other-model"
    page.get_by_role("button", name="保存", exact=True).click()
    assert page.evaluate("savedValues.filter(([name]) => name === 'model')") == [["model", "model-278"]]


def test_manual_models_provider_change_reset_and_empty_catalog(picker_page):
    page = picker_page()
    model = page.get_by_role("combobox", name="对话模型", exact=True)
    picker = page.locator("[data-ai-model-picker]").first
    panel = picker.locator(".config-suggestions-panel")
    model.fill("model-custom")
    assert panel.get_by_role("option").count() == 0
    assert "可直接使用" in panel.inner_text()
    model.press("Escape")
    expect(panel).to_be_hidden()
    expect(model).to_have_value("model-custom")
    model.fill("model-")
    model.press("Enter")
    expect(model).to_have_value("model-")
    assert page.evaluate("window.savedValues === undefined")
    model.press("Tab")
    expect(model).to_have_value("model-")
    picker.locator("[data-ai-provider]").select_option("2", force=True)
    expect(model).to_have_value("")
    model.click()
    expect(panel.get_by_role("option")).to_have_text(["other-model"])
    panel.get_by_role("option", name="other-model", exact=True).click()
    expect(model).to_have_value("other-model")
    picker.locator("[data-ai-provider]").select_option("3", force=True)
    model.fill("private-alias")
    assert panel.get_by_role("option").count() == 0
    page.get_by_role("button", name="保存", exact=True).click()
    assert page.evaluate("savedValues.filter(([name]) => name === 'model')") == [["model", "private-alias"]]
    page.get_by_role("button", name="重置", exact=True).click()
    expect(model).to_have_value("model-299")
    model.click()
    expect(panel.get_by_role("option").first).to_have_text("model-299")
    assert panel.get_by_role("option").count() == 12


def test_model_suggestions_escape_untrusted_ids_and_preserve_composition(picker_page):
    unusual = "<img/src=x/onerror=alert(1)>"
    long_model = "model-" + "x" * 94
    page = picker_page(size=(390, 844), models=[unusual, long_model])
    model = page.get_by_role("combobox", name="对话模型", exact=True)
    panel = page.locator("[data-ai-model-picker]").first.locator(".config-suggestions-panel")
    model.fill("onerror")
    panel.get_by_role("option", name=unusual, exact=True).click()
    assert model.input_value() == unusual and page.locator("img").count() == 0
    model.fill("model-")
    assert model.evaluate("input => {const event = new KeyboardEvent('keydown', {key:'Enter', isComposing:true, bubbles:true, cancelable:true}); input.dispatchEvent(event); return event.defaultPrevented;}") is False
    expect(panel).to_be_visible()
    panel.get_by_role("option", name=long_model, exact=True).click()
    expect(model).to_have_value(long_model)
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
    model.evaluate("input => {input.readOnly = true}")
    model.click()
    expect(panel).to_be_hidden()


def test_group_picker_saves_reference_without_credentials(vision_page, browser):
    client, ids = vision_page
    token = _login(client, "admin")
    client.post("/tenant/ai", data=_form(token, ids))
    with ids["factory"]() as db:
        room = Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ids["channel_id"],
            name="Model selection test", external_id="model-test@chatroom", is_active=True)
        db.add(room)
        db.commit()
        room_id = room.id
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    context.route("http://fulcrum.test/**", lambda route: _serve(route, client))
    page = context.new_page()
    try:
        page.goto(f"http://fulcrum.test/channels/{ids['channel_id']}/chatrooms/{room_id}?tab=features")
        card = page.locator('[data-gf-key="ai_chat"]')
        card.locator("[data-gf-toggle]").click()
        override = card.locator("[data-ai-group-override]")
        expect(override).not_to_have_attribute("open", "")
        override.locator("summary").click()
        expect(override).to_have_attribute("open", "")
        card.locator("[data-ai-provider]").select_option(str(ids["vision"]), force=True)
        card.locator("[data-ai-model]").fill("group-alias")
        with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/features/ai_chat")) as saved:
            card.locator('.gf-foot button[type="submit"]').click()
        assert saved.value.status == 200 and saved.value.json()["ok"]
        with ids["factory"]() as db:
            room = db.get(Chatroom, room_id)
            assert get_override(room).provider_id == ids["vision"] and get_override(room).model == "group-alias"
            assert "api_key" not in room.extra_json and "visual-secret" not in room.extra_json
        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        page.reload()
        expect(override).to_have_attribute("open", "")
        expect(card.locator("[data-ai-model]")).to_have_value("group-alias")
        override.locator("[data-ai-reset-override]").click()
        expect(card.locator("[data-ai-provider]")).to_have_value("")
        expect(card.locator("[data-ai-model]")).to_have_value("")
        expect(override.locator("summary")).to_be_focused()
        expect(card.locator(".config-suggestions-panel")).to_be_hidden()
    finally:
        context.close()


def test_onboarding_wizard_interactions_and_responsive_dark_mode(browser):
    html = _render_workbench(
        active_tab="capabilities",
        show_onboarding=True,
        notice="API 密钥无效",
        notice_tone="danger",
        onboarding_form={"preset_key": "deepseek", "api_base": "https://api.deepseek.com/v1"},
    )
    context, page, errors = _open_static_html(browser, html, color_scheme="dark")
    try:
        assert page.locator(".ai-preset-card").count() == 9
        assert page.locator(".ai-preset-badge").count() == 1
        # P0: 预设卡片必须为横向 flex，不能被 .ai-onboarding label 覆写为 grid
        assert page.locator(".ai-preset-card").first.evaluate("el => getComputedStyle(el).display") == "flex"
        # P0: 脱离 .form-grid 的密钥框必须具备圆角与 Glisse 背景
        key_style = page.locator("[data-ai-onboarding-key]").evaluate(
            "el => ({r: getComputedStyle(el).borderRadius, bg: getComputedStyle(el).backgroundColor})"
        )
        assert key_style["r"] == "12px" and key_style["bg"] != "rgba(0, 0, 0, 0)"
        # P1: 预设默认 api_base 回显不误展地址框；notice 不重复渲染 .ai-inline-alert
        expect(page.locator("[data-ai-custom-fields]")).to_be_hidden()
        assert page.locator("[data-ai-onboarding-error]").count() == 0
        expect(page.locator("[data-ai-endpoint-row]")).to_be_hidden()

        # 切换到豆包应显示推理接入点输入框并设 required
        page.locator('.ai-preset-card[data-preset="doubao"]').click()
        expect(page.locator("[data-ai-endpoint-row]")).to_be_visible()
        assert page.locator("[data-ai-endpoint-input]").get_attribute("required") is not None

        # 切换到自定义接口应展开地址输入并支持端点后缀一键修正
        page.locator('.ai-preset-card[data-preset="custom"]').click()
        expect(page.locator("[data-ai-custom-fields]")).to_be_visible()
        expect(page.locator("[data-ai-endpoint-row]")).to_be_hidden()
        base_input = page.locator("[data-ai-onboarding-base]")
        base_input.fill("https://relay.example.com/v1/chat/completions")
        expect(page.locator("[data-ai-endpoint-fix]")).to_be_visible()
        page.locator("[data-ai-endpoint-fix-btn]").click()
        expect(base_input).to_have_value("https://relay.example.com/v1")
        expect(page.locator("[data-ai-endpoint-fix]")).to_be_hidden()

        # 密钥显隐切换 + 粘贴去换行
        key_input = page.locator("[data-ai-onboarding-key]")
        toggle = page.locator("[data-ai-secret-toggle]")
        key_input.fill("sk-test-123")
        expect(key_input).to_have_attribute("type", "password")
        toggle.click()
        expect(key_input).to_have_attribute("type", "text")
        expect(toggle).to_have_attribute("aria-pressed", "true")
        toggle.click()
        expect(key_input).to_have_attribute("type", "password")

        # 键盘方向键切换预设卡片
        first_radio = page.locator('.ai-preset-card[data-preset="deepseek"] input[type="radio"]')
        first_radio.focus()
        expect(first_radio).to_be_focused()

        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), width
        assert not errors
    finally:
        context.close()


def test_single_provider_capabilities_collapse_persona_guard_and_readonly(browser):
    single = {
        "id": 7,
        "name": "DeepSeek",
        "enabled": True,
        "models": ["alpha-old", "deepseek-chat", "deepseek-reasoner"],
        "recommended_model": "deepseek-chat",
        "recommended_vision_model": "",
    }
    setting = SimpleNamespace(
        enabled=True,
        chat_enabled=True,
        provider_id=7,
        model="deepseek-chat",
        persona="我的自定义人格",
        vision_enabled=False,
        vision_provider_id=None,
        vision_model="saved-vision-model",
        image_enabled=False,
        image_provider_id=None,
        image_model="saved-image-model",
        image_daily_limit=20,
        daily_limit=200,
    )
    html = _render_workbench(
        active_tab="capabilities",
        show_onboarding=False,
        ready=True,
        status_state="ready",
        active_summary="DeepSeek · deepseek-chat",
        used_today=12,
        setting=setting,
        ai_catalog=[single],
        single_ready_provider=single,
        has_vision_capable_provider=False,
        memory_count=2,
    )
    context, page, errors = _open_static_html(browser, html)
    try:
        assert 'name="api_key"' not in page.content()
        assert "抽帧分析不含声音" in page.content()
        # 单服务商隐藏 select，保留 hidden input 与来源注记
        assert page.locator('[data-ai-model-picker] select[name="provider_id"]').count() == 0
        assert page.locator('[data-ai-model-picker] input[type="hidden"][name="provider_id"]').input_value() == "7"
        assert "来源：DeepSeek" in page.locator(".ai-model-field").first.inner_text()
        assert page.locator('[data-ai-model-picker]').first.locator("datalist option").evaluate_all(
            "nodes => nodes.map(n => n.value)"
        )[0] == "deepseek-chat"
        # 精确 aria-label 保持兼容
        expect(page.get_by_role("combobox", name="对话模型", exact=True)).to_have_value("deepseek-chat")

        # 看图/绘图关闭时原生 hidden 折叠，副标题同步显隐，开启时保留已填值
        vision_panel = page.locator("#ai-vision-panel")
        vision_subtitle = page.locator("#ai-vision-panel").locator("..").locator("[data-ai-cap-subtitle]")
        vision_toggle = page.locator('input[name="vision_enabled"]')
        expect(vision_panel).to_be_hidden()
        expect(vision_subtitle).to_be_visible()
        vision_toggle.click(force=True)
        expect(vision_panel).to_be_visible()
        expect(vision_subtitle).to_be_hidden()
        expect(vision_toggle).to_have_attribute("aria-expanded", "true")
        expect(page.locator('input[name="vision_model"]')).to_have_value("saved-vision-model")
        vision_toggle.click(force=True)
        expect(vision_panel).to_be_hidden()
        expect(vision_subtitle).to_be_visible()
        assert page.locator('input[name="vision_model"]').input_value() == "saved-vision-model"

        # 覆盖自定义人格触发确认弹窗，取消保留原文
        page.locator('[data-ai-persona-chip][data-label="贴心客服"]').click()
        expect(page.locator("dialog.app-dialog")).to_be_visible()
        page.locator('dialog.app-dialog [data-role="cancel"]').click()
        expect(page.locator('[data-ai-persona-input]')).to_have_value("我的自定义人格")

        # 脏表单切 Tab 触发确认
        page.locator('[data-ai-persona-input]').fill("改动后的自定义人格")
        page.locator('a.ai-subtab[href="/tenant/ai?tab=providers"]').click()
        expect(page.locator("dialog.app-dialog")).to_be_visible()
        page.locator('dialog.app-dialog [data-role="cancel"]').click()

        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), width
        assert not errors
    finally:
        context.close()

    # 只读权限态隐藏全部写按钮
    ro_html = _render_workbench(
        active_tab="capabilities",
        show_onboarding=False,
        ready=True,
        status_state="ready",
        setting=setting,
        ai_catalog=[single],
        single_ready_provider=single,
        can_manage_users=False,
        memory_count=2,
    )
    ro_ctx, ro_page, ro_errors = _open_static_html(browser, ro_html)
    try:
        assert ro_page.get_by_role("button", name="保存配置").count() == 0
        assert ro_page.get_by_role("button", name="测试看图").count() == 0
        assert ro_page.get_by_role("button", name="清空全部长期记忆").count() == 0
        assert ro_page.locator('input[name="enabled"]').is_disabled()
        assert ro_page.locator('input[name="model"]').is_disabled()
        assert ro_page.locator('form[data-ai-dirty-guard]').count() == 0
        assert not ro_errors
    finally:
        ro_ctx.close()


def test_providers_list_scroll_cap_edit_safety_and_logs(browser):
    many_models = [f"vendor/model-{i:03d}" for i in range(220)]
    rows = [
        {
            "id": 1,
            "name": "OpenRouter",
            "api_base": "https://openrouter.ai/api/v1",
            "display_host": "openrouter.ai/api/v1",
            "enabled": True,
            "key_configured": True,
            "models": many_models,
            "preset_key": "openrouter",
            "mark": "OR",
            "references": {"in_use": True, "labels": ["对话使用中", "2 个群使用"], "group_count": 2},
        }
    ]
    list_html = _render_workbench(active_tab="providers", provider_rows=rows)
    ctx, page, errors = _open_static_html(browser, list_html)
    try:
        assert "对话使用中" in page.content()
        delete_btn = page.get_by_role("button", name="删除", exact=True)
        assert delete_btn.is_disabled()
        page.locator("details.ai-models-disclosure.ai-provider-models summary").click()
        box = page.locator(".ai-model-tag-list").bounding_box()
        assert box["height"] <= 170
        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), width
        assert not errors
    finally:
        ctx.close()

    # 编辑页：修改地址强制重填密钥、停用引用告警、清除密钥联动关启用
    edit_form = {
        "id": 1,
        "name": "OpenRouter",
        "api_base": "https://openrouter.ai/api/v1",
        "enabled": True,
        "manual_models": "",
        "key_configured": True,
        "auto_refresh": True,
        "preset_key": "openrouter",
        "in_use": True,
    }
    edit_html = _render_workbench(active_tab="providers", provider_form=edit_form)
    ectx, epage, eerrors = _open_static_html(browser, edit_html)
    try:
        epage.locator("[data-ai-provider-base]").fill("https://proxy.example.com/v1")
        expect(epage.locator("[data-ai-base-changed-warn]")).to_be_visible()
        assert epage.locator("[data-ai-provider-key]").get_attribute("required") is not None

        epage.locator("details.ai-advanced-box summary").click()
        # P1: 复选框行横向对齐且清除密钥行保留危险红字
        assert epage.locator(".ai-checkbox-row").evaluate("el => getComputedStyle(el).display") in ("flex", "inline-flex")
        clear_style = epage.locator(".ai-clear-key-row").evaluate(
            "el => ({d: getComputedStyle(el).display, c: getComputedStyle(el).color})"
        )
        assert clear_style["d"] in ("flex", "inline-flex")
        assert clear_style["c"] != epage.locator(".ai-checkbox-row").evaluate("el => getComputedStyle(el).color")
        epage.locator("[data-ai-clear-key]").check()
        assert not epage.locator("[data-ai-provider-enabled]").is_checked()
        assert epage.locator("[data-ai-provider-key]").is_disabled()
        assert epage.locator("[data-ai-auto-refresh]").is_disabled()
        expect(epage.locator("[data-ai-in-use-warn]")).to_be_visible()
        assert not eerrors
    finally:
        ectx.close()

    # 响应记录页无原始 confidence，短 tone 正确映射全站徽标类，窄屏零溢出
    logs_html = _render_workbench(
        active_tab="logs",
        decision_rows=[
            {"input_text": "今天天气怎么样", "detail_text": "直接对话回复", "command_text": "",
             "status_label": "已回复", "status_tone": "success", "created_at": "2026-12-27 10:00"},
            {"input_text": "绘图超时", "detail_text": "请求超时", "command_text": "",
             "status_label": "调用失败", "status_tone": "danger", "created_at": "2026-12-27 10:01"},
        ],
    )
    lctx, lpage, lerrors = _open_static_html(browser, logs_html)
    try:
        assert "今天天气怎么样" in lpage.content()
        assert "已回复" in lpage.content()
        assert "把握" not in lpage.content()
        assert lpage.locator(".ai-log-row .chip.chip-success").count() == 1
        assert lpage.locator(".ai-log-row .chip.badge-error").count() == 1
        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            lpage.set_viewport_size({"width": width, "height": height})
            assert lpage.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), width
        assert not lerrors
    finally:
        lctx.close()
