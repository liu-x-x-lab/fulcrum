"""POST /tenant/ai/quick-connect 一体化一键接入全场景单测（不访问真实外部服务）。"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from sqlalchemy import select

from app.models.entities import AiProvider, TenantAiSetting
from app.services import ai_dispatch, ai_memory, ai_providers
from app.services.security import decrypt_secret
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


@pytest.fixture
def quick_connect_ctx(provider_page_context, monkeypatch):
    monkeypatch.setattr(ai_memory, "list_banks", lambda tenant_id: None)
    return provider_page_context


def _query(response):
    parsed = urlsplit(response.headers["location"])
    return parsed.path, parse_qs(parsed.query)


def _post(client, token, **overrides):
    data = {
        "csrf_token": token,
        "preset_key": "deepseek",
        "name": "",
        "api_base": "",
        "api_key": "sk-test-secret-1234",
        "endpoint_id": "",
        "pending_provider_id": "",
        "custom_model": "",
        **overrides,
    }
    return client.post("/tenant/ai/quick-connect", data=data, follow_redirects=False)


def test_quick_connect_preset_success_and_auto_dedup_name(quick_connect_ctx, monkeypatch):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    monkeypatch.setattr(
        ai_providers,
        "probe_models",
        lambda config: ai_providers.FetchModelsResult(True, ["other-m", "deepseek-chat"], "", ""),
    )
    monkeypatch.setattr(ai_dispatch, "test_connection", lambda config: (True, "连接成功，模型回复：ok"))

    resp = _post(client, token)
    path, query = _query(resp)
    assert resp.status_code == 303 and path == "/tenant/ai"
    assert query["tone"] == ["success"] and "deepseek-chat" in unquote(query["notice"][0])

    with ids["factory"]() as db:
        provider = db.scalar(select(AiProvider))
        setting = db.scalar(select(TenantAiSetting))
        assert provider.name == "DeepSeek"
        assert decrypt_secret(provider.api_key_encrypted) == "sk-test-secret-1234"
        assert setting.enabled is True and setting.chat_enabled is True
        assert setting.provider_id == provider.id and setting.model == "deepseek-chat"

    # 第二次用同一预设留空名称，应自动去重为 "DeepSeek (2)"。
    resp2 = _post(client, token)
    assert resp2.status_code == 303
    with ids["factory"]() as db:
        names = list(db.scalars(select(AiProvider.name).order_by(AiProvider.id)))
        assert names == ["DeepSeek", "DeepSeek (2)"]


def test_quick_connect_chat_test_failure_keeps_provider_and_catalog(quick_connect_ctx, monkeypatch):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    monkeypatch.setattr(
        ai_providers,
        "probe_models",
        lambda config: ai_providers.FetchModelsResult(True, ["deepseek-chat", "deepseek-reasoner"], "", ""),
    )
    monkeypatch.setattr(ai_dispatch, "test_connection", lambda config: (False, "模型暂不可用"))

    resp = _post(client, token)
    path, query = _query(resp)
    assert resp.status_code == 303 and path == "/tenant/ai" and query["tone"] == ["warning"]
    notice = unquote(query["notice"][0])
    assert "已保存" in notice and "模型暂不可用" in notice
    with ids["factory"]() as db:
        provider = db.scalar(select(AiProvider))
        setting = db.scalar(select(TenantAiSetting))
        assert provider is not None and ai_providers.available_models(provider) == ["deepseek-chat", "deepseek-reasoner"]
        assert setting.enabled is False and setting.provider_id == provider.id and setting.model == "deepseek-chat"


@pytest.mark.parametrize(
    ("error_kind", "msg"),
    [
        ("auth", "API 密钥无效或权限不足，请检查是否复制完整"),
        ("quota", "服务商账户余额或免费额度不足，请前往服务商控制台确认"),
        ("network", "暂时无法连接到服务商，请检查网络或服务地址是否正确"),
    ],
)
def test_quick_connect_auth_quota_timeout_does_not_persist_or_echo_key(quick_connect_ctx, monkeypatch, error_kind, msg):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    monkeypatch.setattr(
        ai_providers,
        "probe_models",
        lambda config: ai_providers.FetchModelsResult(False, [], error_kind, msg),
    )

    resp = _post(client, token, api_key="sk-never-echo-999")
    assert resp.status_code == 200
    assert resp.text.count(msg) == 1 and "sk-never-echo-999" not in resp.text
    with ids["factory"]() as db:
        assert db.scalar(select(AiProvider)) is None
        assert db.scalar(select(TenantAiSetting)) is None


def test_quick_connect_preset_unsupported_models_falls_back_to_recommended(quick_connect_ctx, monkeypatch):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    monkeypatch.setattr(
        ai_providers,
        "probe_models",
        lambda config: ai_providers.FetchModelsResult(False, [], "unsupported", "该服务商不支持自动读取模型列表"),
    )
    called = []
    monkeypatch.setattr(ai_dispatch, "test_connection", lambda config: (called.append(config.model) or True, "ok"))

    resp = _post(client, token, preset_key="deepseek")
    path, query = _query(resp)
    assert resp.status_code == 303 and path == "/tenant/ai" and query["tone"] == ["success"]
    assert called == ["deepseek-chat"]
    assert "不支持自动读取目录" in unquote(query["notice"][0])
    with ids["factory"]() as db:
        provider = db.scalar(select(AiProvider))
        setting = db.scalar(select(TenantAiSetting))
        assert provider is not None and setting.enabled is True and setting.model == "deepseek-chat"


def test_quick_connect_preset_unsupported_models_chat_fail_does_not_persist(quick_connect_ctx, monkeypatch):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    monkeypatch.setattr(
        ai_providers,
        "probe_models",
        lambda config: ai_providers.FetchModelsResult(False, [], "unsupported", "该服务商不支持自动读取模型列表"),
    )
    monkeypatch.setattr(
        ai_dispatch,
        "test_connection",
        lambda config: (False, "API 密钥无效或权限不足，请检查是否复制完整"),
    )

    resp = _post(client, token, api_key="sk-bad-fallback")
    assert resp.status_code == 200 and "密钥无效" in resp.text and "sk-bad-fallback" not in resp.text
    with ids["factory"]() as db:
        assert db.scalar(select(AiProvider)) is None
        assert db.scalar(select(TenantAiSetting)) is None


def test_quick_connect_custom_unsupported_models_enters_step2_and_completes(quick_connect_ctx, monkeypatch):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    monkeypatch.setattr(
        ai_providers,
        "probe_models",
        lambda config: ai_providers.FetchModelsResult(False, [], "unsupported", "该服务商不支持自动读取模型列表"),
    )

    resp1 = _post(
        client,
        token,
        preset_key="custom",
        name="My Proxy",
        api_base="https://proxy.example/v1",
        api_key="sk-custom-step1",
    )
    assert resp1.status_code == 200
    assert "补填 1 个模型名称" in resp1.text and "sk-custom-step1" not in resp1.text
    with ids["factory"]() as db:
        provider = db.scalar(select(AiProvider))
        assert provider is not None and provider.name == "My Proxy"
        assert db.scalar(select(TenantAiSetting)) is None
        pid = provider.id

    # Step-2 模型名校验失败时应保留已保存的服务商名称和地址，且仅就近报错一次。
    resp_invalid = _post(
        client,
        token,
        pending_provider_id=str(pid),
        custom_model="bad model",
        api_key="",
    )
    assert resp_invalid.status_code == 200
    assert "My Proxy" in resp_invalid.text and "https://proxy.example/v1" in resp_invalid.text
    assert resp_invalid.text.count("模型名称不能超过 100 个字符") == 1
    assert "「」（）" not in resp_invalid.text

    # Step-2 失败时停留在原地且不创建 TenantAiSetting。
    monkeypatch.setattr(ai_dispatch, "test_connection", lambda config: (False, "调用失败，请检查模型名称"))
    resp_fail = _post(
        client,
        token,
        pending_provider_id=str(pid),
        custom_model="bad-model",
        api_key="",
    )
    assert resp_fail.status_code == 200 and resp_fail.text.count("调用失败，请检查模型名称") == 1
    with ids["factory"]() as db:
        assert db.scalar(select(TenantAiSetting)) is None

    # Step-2 成功时合并 manual_models 并启用 AI 助手。
    monkeypatch.setattr(ai_dispatch, "test_connection", lambda config: (True, "ok"))
    resp_ok = _post(
        client,
        token,
        pending_provider_id=str(pid),
        custom_model="my-custom-llm",
        api_key="",
    )
    path, query = _query(resp_ok)
    assert resp_ok.status_code == 303 and path == "/tenant/ai" and query["tone"] == ["success"]
    with ids["factory"]() as db:
        provider = db.get(AiProvider, pid)
        setting = db.scalar(select(TenantAiSetting))
        assert "my-custom-llm" in ai_providers.stored_models(provider.manual_models_json)
        assert setting.enabled is True and setting.chat_enabled is True and setting.model == "my-custom-llm"


def test_quick_connect_rejects_endpoint_suffix_missing_doubao_id_and_guards(quick_connect_ctx):
    client, ids = quick_connect_ctx
    token = _login(client, "admin")
    resp = _post(client, token, preset_key="custom", api_base="https://proxy.example/v1/chat/completions")
    assert resp.status_code == 200 and "/chat/completions" in resp.text and "sk-test-secret-1234" not in resp.text

    resp_db = _post(client, token, preset_key="doubao", endpoint_id="")
    assert resp_db.status_code == 200 and "接入点 ID" in resp_db.text and "sk-test-secret-1234" not in resp_db.text

    # CSRF 拒绝
    assert _post(client, "bad-csrf").status_code == 403
    with ids["factory"]() as db:
        assert db.scalar(select(AiProvider)) is None

    # 非管理员拒绝
    op_token = _login(client, "operator")
    assert _post(client, op_token).status_code == 403


def test_workbench_subscription_readonly_and_decision_labels(quick_connect_ctx):
    from types import SimpleNamespace
    from app.core.tenant_context import tenant_scope
    from app.web.shared import ai_workbench

    _client, ids = quick_connect_ctx
    expired_admin = SimpleNamespace(
        tenant_id=ids["alpha"],
        role="tenant_admin",
        roles=("tenant_admin",),
        tenant_status="active",
        subscription_status="expired",
        subscription_expires_at=None,
    )
    active_admin = SimpleNamespace(
        tenant_id=ids["alpha"],
        role="tenant_admin",
        roles=("tenant_admin",),
        tenant_status="active",
        subscription_status="active",
        subscription_expires_at=None,
    )
    with tenant_scope(ids["alpha"]), ids["factory"]() as db:
        ro_ctx = ai_workbench.build_ai_workbench_context(
            db,
            principal=expired_admin,
            active_tab="providers",
            provider_form={"id": "", "name": "Blocked"},
        )
        assert ro_ctx["subscription_readonly"] is True
        assert ro_ctx["provider_form"] is None

        ok_ctx = ai_workbench.build_ai_workbench_context(
            db,
            principal=active_admin,
            active_tab="providers",
            provider_form={"id": "", "name": "Allowed"},
        )
        assert ok_ctx["subscription_readonly"] is False
        assert ok_ctx["provider_form"] == {"id": "", "name": "Allowed"}

    expected_meta = {
        "routed": ("已执行命令", "success"),
        "chatted": ("已回复", "success"),
        "image_generated": ("已生成图片", "success"),
        "image_edited": ("已改图", "success"),
        "asked": ("已追问确认", "info"),
        "no_match": ("未命中功能", "muted"),
        "low_confidence": ("意图不明确", "warning"),
        "image_error": ("绘图失败", "danger"),
        "error": ("调用失败", "danger"),
        "rejected": ("已拒绝", "warning"),
    }
    assert ai_workbench.DECISION_STATUS_META == expected_meta
