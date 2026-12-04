"""AI 供应商管理；所有变更均受租户管理员、CSRF 和订阅边界约束。"""

from time import monotonic
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError

from app.services import ai_providers
from app.services.plugin_runtime.text_generation import PluginTextGenerationClient, PluginTextGenerationError
from app.services.saas_auth import has_tenant_role
from app.services.tenant_admin import require_tenant_mutation_allowed
from app.web.auth_common import require_tenant_csrf
from app.web.shared.access import enforce_role, get_session, require_user
from app.web.shared.presentation import render

router = APIRouter(prefix="/tenant/ai-providers", tags=["tenant-ai-providers"])

PROVIDER_PRESETS = (
    ("openai", "OpenAI", "https://api.openai.com/v1"),
    ("deepseek", "DeepSeek", "https://api.deepseek.com"),
    ("moonshot", "Moonshot（Kimi）", "https://api.moonshot.cn/v1"),
)


def _redirect(message: str, *, provider_id: int | None = None, error: bool = False):
    selection = f"&provider_id={provider_id}" if provider_id is not None else ""
    return RedirectResponse(
        f"/tenant/ai-providers?notice={quote(message)}&tone={'danger' if error else 'success'}{selection}",
        status_code=303,
    )


def _page(request, db, *, form=None, model_form=None, selected_provider_id=None, notice="", error=False):
    providers = ai_providers.list_providers(db)
    selected_id = str(form["id"]) if form is not None else str(selected_provider_id or request.query_params.get("provider_id", ""))
    selected = next((item for item in providers if str(item.id) == selected_id), None)
    if selected_provider_id is not None and selected is None:
        return _redirect("AI 供应商已不存在，请重新选择", error=True)
    if form is None and selected is None and providers:
        selected = providers[0]

    rows = []
    detail = None
    for item in providers:
        models = ai_providers.available_models(item)
        row = {"id": item.id, "name": item.name, "enabled": item.enabled, "model_count": len(models)}
        rows.append(row)
        if item is selected:
            detail = {**row, "api_base": item.api_base, "key_configured": bool(item.api_key_encrypted),
                      "revision": item.revision}
            if form is None:
                fetched = set(ai_providers.stored_models(item.models_json))
                manual = set(ai_providers.stored_models(item.manual_models_json))
                capabilities, groups = ai_providers.provider_references(db, item.id)
                labels = {}
                for title, model in capabilities:
                    if model:
                        labels.setdefault(model, []).append(title)
                for model, count in groups.items():
                    if model:
                        labels.setdefault(model, []).append(f"{count} 个群")
                detail.update(
                    fetched_count=len(fetched), manual_count=len(manual), capabilities=capabilities,
                    group_count=sum(groups.values()), unlisted_count=len(labels.keys() - set(models)),
                    models=[{"id": model, "fetched": model in fetched, "manual": model in manual, "references": labels.get(model, [])}
                            for model in sorted(set(models) | labels.keys())],
                )

    return render(
        request, "tenant_ai_providers.html", page_title="AI 供应商", providers=rows, provider=detail, form=form,
        model_form=model_form, presets=PROVIDER_PRESETS,
        can_manage=has_tenant_role(require_user(request), "tenant_admin"),
        notice=notice or request.query_params.get("notice", ""),
        notice_tone="danger" if error else request.query_params.get("tone", ""),
    )


@router.get("")
def providers_page(request: Request):
    require_user(request)
    with get_session() as db:
        return _page(request, db)


@router.get("/new")
def new_provider_page(request: Request, preset: str = ""):
    enforce_role(request, "tenant_admin")
    name, address = next(((name, address) for key, name, address in PROVIDER_PRESETS if key == preset), ("", ""))
    with get_session() as db:
        return _page(request, db, form={"id": "", "name": name, "api_base": address, "enabled": True})


@router.get("/{provider_id}")
def edit_provider_page(provider_id: int, request: Request):
    enforce_role(request, "tenant_admin")
    with get_session() as db:
        try:
            provider = ai_providers.get_provider(db, provider_id)
        except ValueError as exc:
            return _redirect(str(exc), error=True)
        return _page(request, db, form={"id": provider.id, "revision": provider.revision, "name": provider.name,
            "api_base": provider.api_base, "enabled": provider.enabled})


@router.post("/save")
def save_provider_action(request: Request, provider_id: str = Form(""), name: str = Form(""), api_base: str = Form(""),
                         api_key: str = Form(""), enabled: str = Form(""), manual_models: str | None = Form(None),
                         clear_key: str = Form(""), csrf_token: str = Form(""), revision: int | None = Form(None)):
    principal = enforce_role(request, "tenant_admin")
    with get_session() as db:
        require_tenant_csrf(db, request, csrf_token)
        require_tenant_mutation_allowed(principal)
        try:
            provider = ai_providers.save_provider(db, provider_id=int(provider_id) if provider_id else None, name=name,
                api_base=api_base, api_key=api_key, enabled=enabled == "on", manual_models=manual_models,
                clear_key=clear_key == "on", expected_revision=revision)
            saved_id = provider.id
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            return _page(request, db, form={"id": provider_id, "revision": revision,
                "name": name, "api_base": api_base, "enabled": enabled == "on", "clear_key": clear_key == "on"},
                notice=str(exc) if isinstance(exc, ValueError) else "供应商名称已存在，请刷新后重试", error=True)
    return _redirect("AI 供应商已保存", provider_id=saved_id)


@router.post("/{provider_id}/manual-models")
def edit_manual_models(provider_id: int, request: Request, operation: str = Form(""), revision: int = Form(...),
                       original: str = Form(""), entry: str = Form(""), csrf_token: str = Form("")):
    principal = enforce_role(request, "tenant_admin")
    with get_session() as db:
        require_tenant_csrf(db, request, csrf_token)
        require_tenant_mutation_allowed(principal)
        try:
            provider = ai_providers.get_provider(db, provider_id)
        except ValueError as exc:
            return _redirect(str(exc), error=True)
        try:
            count = ai_providers.update_manual_models(db, provider, revision, operation, original=original, entry=entry)
            db.commit()
        except ValueError as exc:
            db.rollback()
            if operation in {"add", "edit"}:
                return _page(request, db, selected_provider_id=provider_id, model_form={
                    "operation": operation, "original": original, "entry": entry[:50_500], "revision": revision, "error": str(exc),
                })
            return _redirect(str(exc), provider_id=provider_id, error=True)
    message = {"add": f"已添加 {count} 个手动模型", "edit": "手动模型 ID 已更新", "remove": "手动模型已移除"}[operation]
    return _redirect(message, provider_id=provider_id)


@router.post("/{provider_id}/check")
def check_provider(provider_id: int, request: Request, model: str = Form(""), kind: str = Form("catalog"),
                   csrf_token: str = Form("")):
    principal = enforce_role(request, "tenant_admin")
    try:
        with get_session() as db:
            require_tenant_csrf(db, request, csrf_token)
            require_tenant_mutation_allowed(principal)
            provider = ai_providers.get_provider(db, provider_id)
            if kind not in {"catalog", "chat"}:
                raise ValueError("请选择有效的测试方式")
            checked_model = ai_providers.model_name(model) if kind == "chat" else "models-catalog"
            if not checked_model:
                raise ValueError("请输入要测试的模型 ID")
            config = ai_providers.snapshot(provider, principal.tenant_id, checked_model)
            if config is None:
                raise ValueError("请先启用供应商并保存有效的密钥")
            revision = provider.revision
        started = monotonic()
        if kind == "chat":
            client = PluginTextGenerationClient(api_base=config.api_base, model=config.model, api_key=config.api_key)
            result = client.generate(user_prompt="请只回复：ok", timeout_seconds=45, max_tokens=512, max_redirects=0)
            message = "模型已返回文本"
            if result.token_usage:
                message += f" · {result.token_usage} tokens"
        else:
            models = ai_providers.fetch_models(config)
            message = f"模型目录连接成功，返回 {len(models)} 个有效模型"
        elapsed_ms = round((monotonic() - started) * 1000)
        with get_session() as db:
            if ai_providers.get_provider(db, provider_id).revision != revision:
                raise ValueError("供应商配置已改变，请重新测试")
        message += f" · {elapsed_ms} ms"
        ok = True
    except (ValueError, PluginTextGenerationError) as exc:
        message, ok = str(exc), False
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 400)
    return _redirect(message, provider_id=provider_id, error=not ok)


@router.post("/{provider_id}/refresh")
def refresh_provider_models(provider_id: int, request: Request, csrf_token: str = Form("")):
    principal = enforce_role(request, "tenant_admin")
    try:
        with get_session() as db:
            require_tenant_csrf(db, request, csrf_token)
            require_tenant_mutation_allowed(principal)
            provider = ai_providers.get_provider(db, provider_id)
            config = ai_providers.snapshot(provider, principal.tenant_id, "models-catalog")
            if config is None:
                raise ValueError("请先启用供应商并保存密钥")
            revision = provider.revision
        models = ai_providers.fetch_models(config)
        # 请求在数据库会话关闭后执行，回来必须确认地址和密钥未被另一个管理员改变。
        with get_session() as db:
            ai_providers.save_models(db, provider_id, revision, models)
            db.commit()
    except ValueError as exc:
        return _redirect(str(exc), provider_id=provider_id, error=True)
    return _redirect(f"已同步 {len(models)} 个接口模型", provider_id=provider_id)


@router.post("/{provider_id}/delete")
def delete_provider_action(provider_id: int, request: Request, csrf_token: str = Form("")):
    principal = enforce_role(request, "tenant_admin")
    with get_session() as db:
        require_tenant_csrf(db, request, csrf_token)
        require_tenant_mutation_allowed(principal)
        try:
            ai_providers.delete_provider(db, ai_providers.get_provider(db, provider_id))
            db.commit()
        except ValueError as exc:
            db.rollback()
            return _redirect(str(exc), provider_id=provider_id, error=True)
    return _redirect("AI 供应商已删除")
