"""租户员工和订阅信息管理页面。"""

from __future__ import annotations

from urllib.parse import quote, urlencode, urlsplit

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.db import TenantSessionLocal
from app.core.tenant_db import open_tenant_session
from app.core.time import format_shanghai_time
from app.models.saas import Tenant
from app.services.saas_auth import has_tenant_role
from app.services.tenant_admin import (
    TenantAdminError,
    create_tenant_user,
    list_tenant_users,
    reset_tenant_user_password,
    update_tenant_user,
)
from app.models.entities import AiProvider
from app.core.tenant_context import require_tenant_id
from app.services import ai_dispatch, ai_memory, ai_memory_dream, ai_vision, ai_providers
from app.services.tenant_admin import TenantPolicyError, require_tenant_mutation_allowed
from app.services.local_proxy_connector import (
    LocalProxyConnectorError,
    create_proxy_connector,
    disable_proxy_connector,
    issue_activation_code,
    list_proxy_connectors,
)
from app.web.auth_common import (
    TENANT_CSRF_COOKIE,
    TENANT_LOGOUT_PATH,
    TENANT_PASSWORD_PATH,
    require_tenant_csrf,
)
from app.web.shared.ai_workbench import (
    _UNSET,
    build_ai_workbench_context,
    build_provider_form,
    normalize_tab,
)
from app.web.tenant_navigation import build_tenant_navigation


router = APIRouter(prefix="/tenant", tags=["tenant-admin"])
templates = Jinja2Templates(directory="app/templates")


def _require_principal(request: Request):
    """只使用中间件恢复的当前租户员工身份。"""

    principal = getattr(request.state, "current_user", None)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return principal


def _require_tenant_admin(request: Request):
    """员工变更只允许固定角色 tenant_admin。"""

    principal = _require_principal(request)
    if not has_tenant_role(principal, "tenant_admin"):
        raise HTTPException(status_code=403, detail="Permission denied")
    return principal


def _tenant_context(
    request: Request,
    *,
    page_title: str,
    notice: str = "",
    notice_tone: str = "",
    **extra,
) -> dict[str, object]:
    """构造租户治理页面上下文，并保持与业务工作台一致的身份操作。"""

    principal = _require_principal(request)
    context: dict[str, object] = {
        "request": request,
        "page_title": page_title,
        "current_user": principal,
        "module_links": {},
        "notice": notice,
        "notice_tone": notice_tone or ("danger" if notice and "成功" not in notice else "info"),
        "csrf_token": request.cookies.get(TENANT_CSRF_COOKIE, ""),
        "password_action": TENANT_PASSWORD_PATH,
        "logout_action": TENANT_LOGOUT_PATH,
        "format_time": format_shanghai_time,
        "can_manage_users": has_tenant_role(principal, "tenant_admin"),
    }
    context.update(build_tenant_navigation(request.url.path))
    context.update(extra)
    return context


def _redirect(path: str, notice: str, *, danger: bool = False, tone: str = "") -> RedirectResponse:
    """跳转提示中不携带初始密码或其他敏感凭证。"""

    separator = "&" if "?" in path else "?"
    suffix = f"{separator}notice={quote(notice)}"
    chosen_tone = tone or ("danger" if danger else "")
    if chosen_tone:
        suffix += f"&tone={quote(chosen_tone)}"
    return RedirectResponse(url=path + suffix, status_code=303)


def _tenant_admin_error_message(error: TenantAdminError) -> str:
    """把内部错误码转换为稳定中文提示，手机号冲突不泄露其他企业信息。"""

    messages = {
        "mobile_invalid": "请输入有效的手机号",
        "mobile_already_registered": "该手机号已被其他企业账号使用",
        "username_required": "请输入员工账号标识",
        "username_exists": "当前企业已存在相同账号标识",
        "display_name_required": "请输入员工姓名",
        "tenant_role_invalid": "请选择有效的员工角色",
        "last_tenant_admin_required": "必须保留至少一个启用的企业管理员",
        "tenant_user_not_found": "员工账号不存在",
    }
    return messages.get(str(error), "员工信息保存失败")


@router.get("/users", response_class=HTMLResponse)
async def tenant_users_page(request: Request):
    """租户管理员查看员工并执行管理，其他角色只能查看清单。"""

    db = open_tenant_session(TenantSessionLocal)
    try:
        context = _tenant_context(
            request,
            page_title="员工管理",
            notice=request.query_params.get("notice", ""),
            notice_tone=request.query_params.get("tone", ""),
            users=list_tenant_users(db),
            initial_password="",
        )
        return templates.TemplateResponse(request, "tenant_users.html", context)
    finally:
        db.close()


@router.get("/connectors", response_class=HTMLResponse)
async def tenant_connectors_page(request: Request):
    """租户管理员管理 Windows 本地代理连接器和一次性激活码。"""

    _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        context = _tenant_context(
            request,
            page_title="本地代理连接器",
            notice=request.query_params.get("notice", ""),
            notice_tone=request.query_params.get("tone", ""),
            connectors=list_proxy_connectors(db),
            activation_code=request.query_params.get("activation_code", ""),
        )
        return templates.TemplateResponse(request, "tenant_connectors.html", context)
    finally:
        db.close()


@router.post("/connectors")
async def tenant_connector_create_action(
    request: Request,
    name: str = Form(""),
    csrf_token: str = Form(""),
):
    """创建连接器并在当前响应中一次性展示激活码。"""

    _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        try:
            connector = create_proxy_connector(db, name=name)
            code = issue_activation_code(db, connector_id=connector.id)
        except LocalProxyConnectorError as exc:
            return _redirect("/tenant/connectors", f"连接器创建失败：{exc}", danger=True)
        return templates.TemplateResponse(
            request,
            "tenant_connectors.html",
            _tenant_context(
                request,
                page_title="本地代理连接器",
                notice="连接器已创建，请复制本次激活码。离开本页后无法再次查看。",
                connectors=list_proxy_connectors(db),
                activation_code=code,
            ),
            status_code=201,
        )
    finally:
        db.close()


@router.post("/connectors/{connector_id}/disable")
async def tenant_connector_disable_action(
    connector_id: int,
    request: Request,
    csrf_token: str = Form(""),
):
    """停用连接器并吊销设备密钥，断开后的登录会话由统一回收逻辑结束。"""

    _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        try:
            disable_proxy_connector(db, connector_id=connector_id)
        except LocalProxyConnectorError as exc:
            return _redirect("/tenant/connectors", f"连接器停用失败：{exc}", danger=True)
    finally:
        db.close()
    return _redirect("/tenant/connectors", "连接器已停用")


@router.post("/users", response_class=HTMLResponse)
async def tenant_user_create_action(
    request: Request,
    username: str = Form(""),
    mobile: str = Form(""),
    display_name: str = Form(""),
    role: str = Form("readonly"),
    csrf_token: str = Form(""),
):
    """创建员工并在当前成功响应中一次性展示初始密码。"""

    _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        try:
            created = create_tenant_user(
                db,
                username=username,
                mobile=mobile,
                display_name=display_name,
                role=role,
            )
        except TenantAdminError as exc:
            return _redirect("/tenant/users", _tenant_admin_error_message(exc), danger=True)
        context = _tenant_context(
            request,
            page_title="员工管理",
            notice="员工创建成功。请立即安全交付初始密码，离开本页后无法再次查看。",
            users=list_tenant_users(db),
            initial_password=created.initial_password,
        )
        return templates.TemplateResponse(request, "tenant_users.html", context, status_code=201)
    finally:
        db.close()


@router.post("/users/{user_id}")
async def tenant_user_update_action(
    user_id: int,
    request: Request,
    mobile: str = Form(""),
    display_name: str = Form(""),
    role: str = Form("readonly"),
    is_enabled: bool = Form(False),
    csrf_token: str = Form(""),
):
    """更新员工显示名、角色和启停状态。"""

    _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        try:
            update_tenant_user(
                db,
                user_id=user_id,
                mobile=mobile,
                display_name=display_name,
                role=role,
                is_enabled=is_enabled,
            )
        except TenantAdminError as exc:
            return _redirect("/tenant/users", _tenant_admin_error_message(exc), danger=True)
    finally:
        db.close()
    return _redirect("/tenant/users", "员工信息已更新")


@router.post("/users/{user_id}/reset-password", response_class=HTMLResponse)
async def tenant_user_reset_password_action(
    user_id: int,
    request: Request,
    csrf_token: str = Form(""),
):
    """重置员工密码，并只在当前响应展示一次。"""

    _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        try:
            initial_password = reset_tenant_user_password(db, user_id=user_id)
        except TenantAdminError as exc:
            return _redirect("/tenant/users", f"密码重置失败：{exc}", danger=True)
        context = _tenant_context(
            request,
            page_title="员工管理",
            notice="员工密码已重置。请立即安全交付，离开本页后无法再次查看。",
            users=list_tenant_users(db),
            initial_password=initial_password,
        )
        return templates.TemplateResponse(request, "tenant_users.html", context)
    finally:
        db.close()


@router.get("/subscription", response_class=HTMLResponse)
async def tenant_subscription_page(request: Request):
    """所有租户角色都可以查看当前状态和订阅有效期。"""

    principal = _require_principal(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        tenant = db.scalar(select(Tenant).where(Tenant.id == principal.tenant_id))
        if tenant is None:
            raise HTTPException(status_code=404, detail="Tenant not found")
        context = _tenant_context(
            request,
            page_title="订阅信息",
            tenant=tenant,
        )
        return templates.TemplateResponse(request, "tenant_subscription.html", context)
    finally:
        db.close()


_MEMORY_PAGE_SIZE = 30
_MEMORY_NO_STORE = {"Cache-Control": "no-store"}


def _empty_memory_view(*, configured: bool, available: bool, last_dream: dict | None = None) -> dict[str, object]:
    return {
        "configured": configured,
        "available": available,
        "banks": [],
        "has_both_kinds": False,
        "selected_bank_id": "",
        "selected_bank": None,
        "items": [],
        "items_error": "",
        "total": 0,
        "has_more": False,
        "page_size": _MEMORY_PAGE_SIZE,
        "last_dream": last_dream,
    }


def _load_memory_view(
    tenant_id: int,
    labels: dict[str, dict[str, str]],
    *,
    requested_bank_id: str = "",
) -> tuple[int | None, dict[str, object]]:
    """在数据库会话关闭后拉取 Hindsight 记忆库与首屏条目并完成本地化组装。"""

    configured = ai_memory.is_configured()
    if not configured:
        return None, _empty_memory_view(configured=False, available=False)
    raw_banks = ai_memory.list_bank_summaries(tenant_id)
    if raw_banks is None:
        return None, _empty_memory_view(
            configured=True,
            available=False,
            last_dream=ai_memory_dream.latest_dream_summary(tenant_id),
        )
    bank_cards = ai_memory_dream.build_bank_cards(raw_banks, tenant_id=tenant_id, labels=labels)
    kinds = {card["kind"] for card in bank_cards}
    prefix = ai_memory.bank_prefix(tenant_id)
    selected_bank = None
    if requested_bank_id and requested_bank_id.startswith(prefix):
        selected_bank = next((card for card in bank_cards if card["bank_id"] == requested_bank_id), None)
    if selected_bank is None and bank_cards:
        selected_bank = bank_cards[0]

    items: list[dict[str, object]] = []
    items_error = ""
    total = 0
    has_more = False
    selected_bank_id = str(selected_bank["bank_id"]) if selected_bank else ""
    if selected_bank_id:
        listing = ai_memory.list_bank_memories(selected_bank_id, limit=_MEMORY_PAGE_SIZE, offset=0)
        if listing is not None:
            raw_items = listing.get("items") or []
            items = ai_memory_dream.localize_memory_items(raw_items, speaker_names=labels.get("speaker_names") or {})
            total = int(listing.get("total") or len(raw_items))
            has_more = len(raw_items) < total
        else:
            items_error = "加载该会话记忆失败，请稍后重试"
            total = int(selected_bank.get("fact_count") or 0)
    return len(bank_cards), {
        "configured": True,
        "available": True,
        "banks": bank_cards,
        "has_both_kinds": len(kinds) >= 2,
        "selected_bank_id": selected_bank_id,
        "selected_bank": selected_bank,
        "items": items,
        "items_error": items_error,
        "total": total,
        "has_more": has_more,
        "page_size": _MEMORY_PAGE_SIZE,
        "last_dream": ai_memory_dream.latest_dream_summary(tenant_id, selected_bank_id),
    }


async def _parse_memory_payload(request: Request) -> dict[str, object]:
    content_type = request.headers.get("content-type", "").lower()
    if "application/json" in content_type:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}
    form = await request.form()
    return {str(k): v for k, v in form.items()}


def _ai_page_response(
    request: Request,
    db,
    *,
    notice: str = "",
    tone: str = "",
    active_tab: str = "capabilities",
    form_values: dict | None = None,
    provider_form: dict | None = None,
    onboarding_form: dict | None = None,
    onboarding_error: str = "",
    capability_hint: str = "",
    memory_count_override: object = _UNSET,
    memory_view: dict | None = None,
):
    """渲染 AI 助手一体化工作台：能力配置、模型服务、记忆管理与响应记录共用同一上下文。"""

    principal = _require_principal(request)
    workbench = build_ai_workbench_context(
        db,
        principal=principal,
        active_tab=active_tab,
        form_values=form_values,
        provider_form=provider_form,
        onboarding_form=onboarding_form,
        capability_hint=capability_hint,
        memory_count_override=memory_count_override,
        memory_view=memory_view,
    )
    context = _tenant_context(
        request,
        page_title="AI 助手",
        notice=notice,
        notice_tone=tone,
        onboarding_error=onboarding_error,
        **workbench,
    )
    return templates.TemplateResponse(request, "tenant_ai.html", context)


def _unique_provider_name(db, base_name: str) -> str:
    """若服务商名称已存在，自动追加序号避免一键接入中断。"""

    existing = set(db.scalars(select(AiProvider.name)))
    candidate = (base_name or "AI 服务").strip()[:100]
    if candidate not in existing:
        return candidate
    index = 2
    while True:
        suffix = f" ({index})"
        truncated = candidate[: 100 - len(suffix)] + suffix
        if truncated not in existing:
            return truncated
        index += 1


def _choose_onboarding_model(
    models: list[str],
    preset: ai_providers.ProviderPreset | None,
    endpoint_id: str,
) -> str:
    if endpoint_id:
        return endpoint_id
    model_set = set(models)
    if preset is not None:
        if preset.default_model and preset.default_model in model_set:
            return preset.default_model
        for candidate in preset.fallback_models:
            if candidate in model_set:
                return candidate
    return models[0]


@router.get("/ai", response_class=HTMLResponse)
async def tenant_ai_page(request: Request):
    """所有角色可查看 AI 设置状态、记忆管理与决策记录，密钥永不回显；所有 Hindsight HTTP 请求均在 DB 会话关闭后执行。"""

    principal = _require_principal(request)
    tenant_id = int(principal.tenant_id)
    active_tab = normalize_tab(request.query_params.get("tab"))
    mode = request.query_params.get("mode", "").strip().lower()
    edit_raw = request.query_params.get("edit", "").strip()
    capability_hint = request.query_params.get("capability", "").strip()
    requested_bank_id = request.query_params.get("bank_id", "").strip()
    can_manage = has_tenant_role(principal, "tenant_admin")
    labels: dict[str, dict[str, str]] = {"speaker_names": {}, "group_names": {}, "channel_names": {}}
    db = open_tenant_session(TenantSessionLocal)
    try:
        provider_form = None
        if can_manage:
            if mode == "new":
                provider_form = build_provider_form(None)
            elif edit_raw:
                try:
                    edit_id = int(edit_raw)
                    provider = ai_providers.get_provider(db, edit_id)
                except ValueError as exc:
                    return _redirect("/tenant/ai?tab=providers", str(exc), danger=True)
                ref = ai_providers.provider_references(db).get(provider.id)
                provider_form = build_provider_form(provider, in_use=bool(ref and ref.get("in_use")))
        if active_tab == "memories":
            labels = ai_memory_dream.collect_tenant_memory_labels(db, tenant_id)
        workbench = build_ai_workbench_context(
            db,
            principal=principal,
            active_tab=active_tab,
            provider_form=provider_form,
            capability_hint=capability_hint,
            memory_count_override=None,
            memory_view=None,
        )
    finally:
        db.close()

    if active_tab == "memories":
        memory_count, memory_view = _load_memory_view(tenant_id, labels, requested_bank_id=requested_bank_id)
    else:
        banks = ai_memory.list_banks(tenant_id)
        memory_count = None if banks is None else len(banks)
        memory_view = None
    workbench["memory_count"] = memory_count
    workbench["memory_view"] = memory_view
    context = _tenant_context(
        request,
        page_title="AI 助手",
        notice=request.query_params.get("notice", ""),
        notice_tone=request.query_params.get("tone", ""),
        onboarding_error="",
        **workbench,
    )
    return templates.TemplateResponse(request, "tenant_ai.html", context)


@router.get("/ai/memory")
async def tenant_ai_memory_legacy_redirect(request: Request):
    """旧记忆星系独立页已下线，平滑 303 重定向至 AI 助手记忆管理标签页。"""

    _require_principal(request)
    params: dict[str, str] = {"tab": "memories"}
    for key in ("notice", "tone"):
        value = request.query_params.get(key, "").strip()
        if value:
            params[key] = value
    return RedirectResponse(f"/tenant/ai?{urlencode(params, quote_via=quote)}", status_code=303)


@router.get("/ai/memories/items")
async def tenant_ai_memory_items(
    request: Request,
    bank_id: str = "",
    q: str = "",
    offset: int = 0,
    limit: int = _MEMORY_PAGE_SIZE,
):
    """异步分页/关键词查询指定记忆库的本地化记忆条目（readonly+ 可读，强校验租户前缀）。"""

    principal = _require_principal(request)
    tenant_id = int(principal.tenant_id)
    target_bank = str(bank_id or "").strip()
    if not target_bank or not target_bank.startswith(ai_memory.bank_prefix(tenant_id)):
        return JSONResponse({"ok": False, "notice": "无权访问该记忆库"}, status_code=403, headers=_MEMORY_NO_STORE)

    db = open_tenant_session(TenantSessionLocal)
    try:
        labels = ai_memory_dream.collect_tenant_memory_labels(db, tenant_id)
    finally:
        db.close()

    if not ai_memory.is_configured():
        return JSONResponse({"ok": False, "notice": "记忆服务未配置"}, status_code=503, headers=_MEMORY_NO_STORE)

    safe_limit = max(1, min(int(limit), 100))
    safe_offset = max(0, int(offset))
    query = str(q or "").strip()
    speaker_names = labels.get("speaker_names") or {}
    if query:
        listing = ai_memory.list_bank_memories(target_bank, limit=250, offset=0)
        if listing is None:
            return JSONResponse({"ok": False, "notice": "记忆服务暂时不可用，请稍后重试"}, status_code=503, headers=_MEMORY_NO_STORE)
        raw_items = listing.get("items") or []
        filtered = ai_memory_dream.localize_memory_items(raw_items, speaker_names=speaker_names, query=query)
        matched = len(filtered)
        items = filtered[safe_offset : safe_offset + safe_limit]
        total = int(listing.get("total") or len(raw_items))
        has_more = safe_offset + len(items) < matched
    else:
        listing = ai_memory.list_bank_memories(target_bank, limit=safe_limit, offset=safe_offset)
        if listing is None:
            return JSONResponse({"ok": False, "notice": "记忆服务暂时不可用，请稍后重试"}, status_code=503, headers=_MEMORY_NO_STORE)
        raw_items = listing.get("items") or []
        items = ai_memory_dream.localize_memory_items(raw_items, speaker_names=speaker_names)
        total = int(listing.get("total") or (safe_offset + len(raw_items)))
        matched = total
        has_more = safe_offset + len(raw_items) < total

    return JSONResponse(
        {
            "ok": True,
            "bank_id": target_bank,
            "items": items,
            "total": total,
            "matched": matched,
            "offset": safe_offset,
            "limit": safe_limit,
            "has_more": has_more,
            "last_dream": ai_memory_dream.latest_dream_summary(tenant_id, target_bank),
        },
        headers=_MEMORY_NO_STORE,
    )


@router.post("/ai/memories/items/delete")
async def tenant_ai_memory_item_delete(request: Request):
    """删除单条记忆条目（tenant_admin + CSRF + 订阅可写 + bank_id 租户前缀强校验）。"""

    principal = _require_tenant_admin(request)
    tenant_id = int(principal.tenant_id)
    payload = await _parse_memory_payload(request)
    submitted_csrf = str(payload.get("csrf_token") or request.headers.get("X-CSRF-Token") or "")
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, submitted_csrf)
        try:
            require_tenant_mutation_allowed(principal)
        except TenantPolicyError:
            return JSONResponse(
                {"ok": False, "notice": "当前订阅已到期，无法删除记忆"},
                status_code=403,
                headers=_MEMORY_NO_STORE,
            )
    finally:
        db.close()

    target_bank = str(payload.get("bank_id") or "").strip()
    if not target_bank or not target_bank.startswith(ai_memory.bank_prefix(tenant_id)):
        return JSONResponse({"ok": False, "notice": "无权访问该记忆库"}, status_code=403, headers=_MEMORY_NO_STORE)
    memory_id = str(payload.get("memory_id") or "").strip()
    if not memory_id:
        return JSONResponse({"ok": False, "notice": "缺少记忆条目编号"}, status_code=400, headers=_MEMORY_NO_STORE)

    status = ai_memory.delete_memory_unit_status(target_bank, memory_id)
    if status == "deleted":
        return JSONResponse(
            {"ok": True, "memory_id": memory_id, "already_deleted": False, "notice": "已删除该条记忆"},
            headers=_MEMORY_NO_STORE,
        )
    if status == "not_found":
        return JSONResponse(
            {"ok": True, "memory_id": memory_id, "already_deleted": True, "notice": "该记忆已不存在，列表已同步"},
            headers=_MEMORY_NO_STORE,
        )
    return JSONResponse(
        {"ok": False, "notice": "删除失败：记忆服务暂时不可用，请稍后重试"},
        status_code=502,
        headers=_MEMORY_NO_STORE,
    )


@router.post("/ai/memories/consolidate")
async def tenant_ai_memory_consolidate(request: Request):
    """手动触发记忆去噪整理（tenant_admin + CSRF + 订阅可写 + 租户级防重并发锁）。"""

    principal = _require_tenant_admin(request)
    tenant_id = int(principal.tenant_id)
    payload = await _parse_memory_payload(request)
    submitted_csrf = str(payload.get("csrf_token") or request.headers.get("X-CSRF-Token") or "")
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, submitted_csrf)
        try:
            require_tenant_mutation_allowed(principal)
        except TenantPolicyError:
            return JSONResponse(
                {"ok": False, "notice": "当前订阅已到期，无法整理记忆"},
                status_code=403,
                headers=_MEMORY_NO_STORE,
            )
    finally:
        db.close()

    target_bank = str(payload.get("bank_id") or "").strip()
    if target_bank and not target_bank.startswith(ai_memory.bank_prefix(tenant_id)):
        return JSONResponse({"ok": False, "notice": "无权访问该记忆库"}, status_code=403, headers=_MEMORY_NO_STORE)

    result = ai_memory_dream.run_dream_for_tenant(
        tenant_id,
        bank_id=target_bank,
        prune_noise=True,
        trigger="manual",
    )
    if result.get("busy"):
        return JSONResponse(
            {"ok": False, "notice": str(result.get("error") or "记忆整理正在进行中，请稍候片刻")},
            status_code=409,
            headers=_MEMORY_NO_STORE,
        )
    if not result.get("ok"):
        return JSONResponse(
            {"ok": False, "notice": "整理失败：记忆服务暂时不可用，请稍后重试"},
            status_code=503,
            headers=_MEMORY_NO_STORE,
        )
    entry = result.get("entry") or {}
    scanned = int(entry.get("total_scanned") or 0)
    pruned = int(entry.get("total_pruned") or 0)
    promoted = int(entry.get("total_promoted") or 0)
    notice = f"整理完成：扫描 {scanned} 条，清理噪声 {pruned} 条，提炼精华 {promoted} 条"
    return JSONResponse(
        {
            "ok": True,
            "pruned": pruned,
            "promoted": promoted,
            "scanned": scanned,
            "notice": notice,
            "last_dream": ai_memory_dream.latest_dream_summary(tenant_id, target_bank),
        },
        headers=_MEMORY_NO_STORE,
    )


@router.post("/ai/quick-connect")
async def tenant_ai_quick_connect_action(
    request: Request,
    preset_key: str = Form("deepseek"),
    name: str = Form(""),
    api_base: str = Form(""),
    api_key: str = Form(""),
    endpoint_id: str = Form(""),
    pending_provider_id: str = Form(""),
    custom_model: str = Form(""),
    csrf_token: str = Form(""),
):
    """0→1 三步一键接入：所有外部 HTTP 请求严格在关闭数据库会话后执行。"""

    principal = _require_tenant_admin(request)
    cleaned_preset_key = str(preset_key or "").strip().lower() or "deepseek"
    cleaned_name = str(name or "").strip()
    cleaned_base = str(api_base or "").strip()
    cleaned_key = str(api_key or "").strip()
    cleaned_endpoint = str(endpoint_id or "").strip()
    cleaned_pending_id = str(pending_provider_id or "").strip()
    cleaned_custom_model = str(custom_model or "").strip()

    # 任何回显结构都严禁包含 api_key；错误态仅下发 onboarding_error，避免与顶部通知条双重展示。
    def render_onboarding_error(notice: str, *, tone: str = "danger", pending_name: str = "", pending_base: str = ""):
        onboarding = {
            "preset_key": cleaned_preset_key,
            "name": cleaned_name,
            "api_base": cleaned_base,
            "endpoint_id": cleaned_endpoint,
            "custom_model": cleaned_custom_model,
            "pending_provider_id": cleaned_pending_id,
            "pending_provider_name": pending_name,
            "pending_provider_base": pending_base,
        }
        is_inline_error = tone in ("danger", "error")
        fresh = open_tenant_session(TenantSessionLocal)
        try:
            return _ai_page_response(
                request,
                fresh,
                notice="" if is_inline_error else notice,
                tone="" if is_inline_error else tone,
                active_tab="capabilities",
                onboarding_form=onboarding,
                onboarding_error=notice if is_inline_error else "",
            )
        finally:
            fresh.close()

    # ── Step-2：自定义接口不支持 /models 时，原位补填 1 个模型名并完成启用 ──
    if cleaned_pending_id:
        db = open_tenant_session(TenantSessionLocal)
        try:
            require_tenant_csrf(db, request, csrf_token)
            require_tenant_mutation_allowed(principal)
            pending_name = ""
            pending_base = ""
            existing_manual: list[str] = []
            try:
                pid = int(cleaned_pending_id)
                provider = ai_providers.get_provider(db, pid)
                if provider.tenant_id != principal.tenant_id:
                    raise ValueError("模型服务不存在或不属于当前租户")
                # 先读取并保留名称和地址，确保后续模型名校验失败时回显不出现空括号。
                pending_name = provider.name
                pending_base = provider.api_base
                existing_manual = ai_providers.stored_models(provider.manual_models_json)
                selected_model = ai_providers.model_name(cleaned_custom_model)
                if not selected_model:
                    raise ValueError("请填写一个可用的模型名称")
                config = ai_providers.snapshot(provider, principal.tenant_id, selected_model)
                if config is None:
                    raise ValueError("该连接尚未启用或缺少密钥，请重新接入")
            except ValueError as exc:
                return _ai_page_response(
                    request,
                    db,
                    notice="",
                    active_tab="capabilities",
                    onboarding_error=str(exc),
                    onboarding_form={
                        "preset_key": cleaned_preset_key,
                        "name": cleaned_name,
                        "api_base": cleaned_base,
                        "endpoint_id": cleaned_endpoint,
                        "custom_model": cleaned_custom_model,
                        "pending_provider_id": cleaned_pending_id,
                        "pending_provider_name": pending_name,
                        "pending_provider_base": pending_base,
                    },
                )
        finally:
            db.close()

        ok, message = ai_dispatch.test_connection(config)
        if not ok:
            return render_onboarding_error(
                message,
                tone="danger",
                pending_name=pending_name,
                pending_base=pending_base,
            )

        db = open_tenant_session(TenantSessionLocal)
        try:
            provider = ai_providers.get_provider(db, pid)
            merged_manual = sorted(set(existing_manual + [selected_model]))
            ai_providers.save_provider(
                db,
                provider_id=provider.id,
                name=provider.name,
                api_base=provider.api_base,
                api_key="",
                enabled=True,
                manual_models="\n".join(merged_manual),
            )
            ai_dispatch.save_ai_setting(
                db,
                enabled=True,
                provider_id=provider.id,
                model=selected_model,
                chat_enabled=True,
            )
            db.commit()
        finally:
            db.close()
        return _redirect(
            "/tenant/ai",
            f"已接入 {pending_name}（当前模型 {selected_model}），去群里 @ 机器人试试吧",
            tone="success",
        )

    # ── Step-1：首次接入（预设或自定义接口） ──
    preset: ai_providers.ProviderPreset | None = None
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        require_tenant_mutation_allowed(principal)
        try:
            if cleaned_preset_key == "custom":
                preset = None
            else:
                preset = ai_providers.get_preset(cleaned_preset_key)
                if preset is None:
                    raise ValueError("请选择有效的服务商预设")
            raw_base = cleaned_base or (preset.api_base if preset else "")
            normalized_base = ai_providers.validate_api_base(raw_base)
            if not cleaned_key:
                raise ValueError("请填写 API 密钥")
            if preset and preset.requires_endpoint_id and not cleaned_endpoint:
                raise ValueError("请填写火山方舟接入点 ID（如 ep-xxxxxxxx）")
            if cleaned_endpoint:
                cleaned_endpoint = ai_providers.model_name(cleaned_endpoint)
            default_title = preset.name if preset else (urlsplit(normalized_base).hostname or "自定义接口")
            unique_name = _unique_provider_name(db, cleaned_name or default_title)
        except ValueError as exc:
            return _ai_page_response(
                request,
                db,
                notice="",
                active_tab="capabilities",
                onboarding_error=str(exc),
                onboarding_form={
                    "preset_key": cleaned_preset_key,
                    "name": cleaned_name,
                    "api_base": cleaned_base,
                    "endpoint_id": cleaned_endpoint,
                    "custom_model": "",
                    "pending_provider_id": "",
                    "pending_provider_name": "",
                    "pending_provider_base": "",
                },
            )
    finally:
        db.close()

    # 关闭会话后再发起外部模型探测请求。
    probe = ai_providers.probe_models(ai_providers.ModelConfig(normalized_base, "models-catalog", cleaned_key))

    if not probe.ok and probe.error_kind != "unsupported":
        return render_onboarding_error(probe.message, tone="danger")

    if probe.error_kind == "unsupported":
        if preset is None:
            db = open_tenant_session(TenantSessionLocal)
            try:
                provider = ai_providers.save_provider(
                    db,
                    provider_id=None,
                    name=unique_name,
                    api_base=normalized_base,
                    api_key=cleaned_key,
                    enabled=True,
                    manual_models="",
                )
                db.commit()
                saved_id = int(provider.id)
                saved_name = provider.name
                saved_base = provider.api_base
            except (ValueError, IntegrityError) as exc:
                db.rollback()
                msg = str(exc) if isinstance(exc, ValueError) else "服务商名称已存在，请重试"
                return render_onboarding_error(msg, tone="danger")
            finally:
                db.close()
            cleaned_pending_id = str(saved_id)
            return render_onboarding_error(
                "连接已保存，该接口不支持自动读取模型列表，请补填 1 个模型名称完成启用",
                tone="warning",
                pending_name=saved_name,
                pending_base=saved_base,
            )

        chosen_model = cleaned_endpoint or preset.default_model
        ok, message = ai_dispatch.test_connection(ai_dispatch.ModelConfig(normalized_base, chosen_model, cleaned_key))
        if not ok:
            return render_onboarding_error(message, tone="danger")
        fallback_models = list(preset.fallback_models)
        if chosen_model and chosen_model not in fallback_models:
            fallback_models.insert(0, chosen_model)
        db = open_tenant_session(TenantSessionLocal)
        try:
            provider = ai_providers.save_provider(
                db,
                provider_id=None,
                name=unique_name,
                api_base=normalized_base,
                api_key=cleaned_key,
                enabled=True,
                manual_models="\n".join(fallback_models),
            )
            ai_dispatch.save_ai_setting(
                db,
                enabled=True,
                provider_id=provider.id,
                model=chosen_model,
                chat_enabled=True,
            )
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            msg = str(exc) if isinstance(exc, ValueError) else "服务商名称已存在，请重试"
            return render_onboarding_error(msg, tone="danger")
        finally:
            db.close()
        return _redirect(
            "/tenant/ai",
            f"已接入 {unique_name}（使用推荐模型 {chosen_model}）；该接口不支持自动读取目录，可在「模型服务 → 高级选项」手动补充模型",
            tone="success",
        )

    # probe.ok：先落库保留已成功拉取的模型目录，再在会话外执行对话测通。
    chosen_model = _choose_onboarding_model(probe.models, preset, cleaned_endpoint)
    db = open_tenant_session(TenantSessionLocal)
    try:
        provider = ai_providers.save_provider(
            db,
            provider_id=None,
            name=unique_name,
            api_base=normalized_base,
            api_key=cleaned_key,
            enabled=True,
            manual_models=cleaned_endpoint,
        )
        ai_providers.save_models(db, provider.id, provider.revision, probe.models)
        db.commit()
        saved_id = int(provider.id)
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        msg = str(exc) if isinstance(exc, ValueError) else "服务商名称已存在，请重试"
        return render_onboarding_error(msg, tone="danger")
    finally:
        db.close()

    ok, message = ai_dispatch.test_connection(ai_dispatch.ModelConfig(normalized_base, chosen_model, cleaned_key))
    db = open_tenant_session(TenantSessionLocal)
    try:
        ai_dispatch.save_ai_setting(
            db,
            enabled=ok,
            provider_id=saved_id,
            model=chosen_model,
            chat_enabled=True,
        )
        db.commit()
    finally:
        db.close()

    if ok:
        return _redirect(
            "/tenant/ai",
            f"已接入 {unique_name}（当前模型 {chosen_model}），去群里 @ 机器人试试吧",
            tone="success",
        )
    return _redirect(
        "/tenant/ai",
        f"服务商与模型列表已保存，但默认模型 {chosen_model} 试聊未通过（{message}），请在下方换选模型后点击「测试对话」",
        tone="warning",
    )


@router.post("/ai")
async def tenant_ai_save_action(
    request: Request,
    enabled: str = Form(""),
    provider_id: str = Form(""),
    model: str = Form(""),
    chat_enabled: str = Form(""),
    persona: str = Form(""),
    vision_enabled: str = Form(""),
    vision_provider_id: str = Form(""),
    vision_model: str = Form(""),
    image_enabled: str = Form(""),
    image_provider_id: str = Form(""),
    image_model: str = Form(""),
    image_daily_limit: str = Form("20"),
    action: str = Form("save"),
    csrf_token: str = Form(""),
):
    """保存 AI 设置；action=test 时额外做一次连接测试，并把中文结果带回页面。"""

    principal = _require_tenant_admin(request)
    db = open_tenant_session(TenantSessionLocal)
    try:
        require_tenant_csrf(db, request, csrf_token)
        require_tenant_mutation_allowed(principal)
        if action == "clear_memory":
            tenant_id = require_tenant_id()
            db.close()
            removed = ai_memory.clear_tenant_memories(tenant_id)
            if removed is None:
                return _redirect("/tenant/ai?tab=memories", "记忆服务未配置或暂时连不上，没有清空", danger=True)
            return _redirect("/tenant/ai?tab=memories", f"已清空 {removed} 个记忆库")
        values = {
            "enabled": enabled == "on", "provider_id": provider_id, "model": model,
            "chat_enabled": chat_enabled == "on", "persona": persona,
            "vision_enabled": vision_enabled == "on", "vision_provider_id": vision_provider_id,
            "vision_model": vision_model,
            "image_enabled": image_enabled == "on", "image_provider_id": image_provider_id,
            "image_model": image_model, "image_daily_limit": image_daily_limit,
        }
        try:
            setting = ai_dispatch.save_ai_setting(db, **values)
        except ValueError as exc:
            db.rollback()
            return _ai_page_response(
                request,
                db,
                notice=str(exc),
                tone="danger",
                active_tab="capabilities",
                form_values=values,
            )
        db.commit()
        if action == "test":
            if not ai_dispatch.is_ai_ready(setting):
                return _redirect("/tenant/ai", "请先启用 AI 助手并选择可用的对话供应商和模型", danger=True)
            config = ai_dispatch.snapshot_setting(setting)
            db.close()
            ok, message = ai_dispatch.test_connection(config)
            return _redirect("/tenant/ai", message, danger=not ok)
        if action == "test_vision":
            config = ai_vision.snapshot_setting(setting)
            db.close()
            ok, message = ai_vision.test_connection(config)
            return _redirect("/tenant/ai", message, danger=not ok)
        return _redirect("/tenant/ai", "AI 设置已保存")
    finally:
        db.close()
