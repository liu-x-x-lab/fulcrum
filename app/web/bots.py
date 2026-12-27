"""机器人列表、详情及管理操作，复用统一角色与租户会话边界。"""

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.time import now_shanghai
from app.models.entities import Bot, BotPlugin, Channel
from app.models.saas import BotBinding
from app.schemas.forms import BotUpdate
from app.services.crud import _stop_binding_connection_if_needed, delete_bot, get_bot, toggle_bot, update_bot
from app.services.ops import create_alert, record_audit, record_health_check
from app.services.runtime import run_bot_status_check
from app.services.tenant_admin import require_tenant_mutation_allowed
from app.web.auth_common import require_tenant_csrf
from app.web.shared.access import enforce_role, get_session
from app.web.shared.operations import _completed_operation_response, _csrf_from_header, _require_operation_csrf


router = APIRouter()


def _redirect_with_notice(path: str, request: Request, *, fragment: str = "") -> RedirectResponse:
    params: dict[str, str] = {}
    for key in ("notice", "tone"):
        value = request.query_params.get(key, "").strip()
        if value:
            params[key] = value
    separator = "&" if "?" in path else "?"
    target = f"{path}{separator}{urlencode(params, quote_via=quote)}" if params else path
    if fragment:
        target = f"{target}#{fragment}"
    return RedirectResponse(url=target, status_code=303)


@router.get("/bots")
async def bots_page(request: Request):
    """机器人列表已合并至账号接入工作台，保留 303 平滑重定向。"""

    return _redirect_with_notice("/channels", request)


@router.get("/bots/{bot_id}")
async def bot_detail_page(request: Request, bot_id: int, return_to: str = ""):
    """按关联未删渠道数量重定向至对应账号工作台或孤儿记录区域。"""

    db = get_session()
    try:
        bot = get_bot(db, bot_id)
        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found")
        channel_ids = list(
            db.scalars(
                select(Channel.id)
                .where(Channel.bot_id == bot_id, Channel.deleted_at.is_(None))
                .order_by(Channel.id.asc())
            ).all()
        )
    finally:
        db.close()

    if len(channel_ids) == 1:
        return _redirect_with_notice(f"/channels/{channel_ids[0]}", request)
    if len(channel_ids) > 1:
        return _redirect_with_notice(f"/channels?bot_id={bot_id}", request)
    return _redirect_with_notice("/channels", request, fragment="orphan-bots")


@router.post("/bots/{bot_id}/release-orphan")
async def release_orphan_bot_action(request: Request, bot_id: int, csrf_token: str = Form("")):
    """仅允许租户管理员软删无关联未删渠道的孤儿记录并释放占用额度。"""

    principal = enforce_role(request, "tenant_admin")
    db = get_session()
    try:
        require_tenant_csrf(db, request, csrf_token or _csrf_from_header(request))
        require_tenant_mutation_allowed(principal)
        bot = get_bot(db, bot_id)
        if not bot or bot.tenant_id != principal.tenant_id:
            raise HTTPException(status_code=404, detail="Bot not found")
        active_channels = int(
            db.scalar(
                select(func.count(Channel.id)).where(Channel.bot_id == bot.id, Channel.deleted_at.is_(None))
            )
            or 0
        )
        if active_channels > 0:
            message = "该记录仍关联账号，请先在账号设置中停用并删除对应账号"
            if request.headers.get("X-Requested-With") == "fetch":
                return JSONResponse({"ok": False, "notice": message, "detail": message}, status_code=409)
            raise HTTPException(status_code=409, detail=message)
        current = now_shanghai()
        for binding in list(bot.plugin_bindings):
            _stop_binding_connection_if_needed(binding)
        bot.deleted_at = current
        bot.is_enabled = False
        bot.status = "deleted"
        for quota_binding in db.scalars(
            select(BotBinding).where(BotBinding.bot_id == bot.id, BotBinding.status.in_(("active", "disabled")))
        ).all():
            quota_binding.status = "released"
            quota_binding.released_at = current
            quota_binding.release_reason = "租户清理孤儿记录"
        db.commit()
        record_audit(db, "bot.release-orphan", "bot", bot.id, f"name={bot.name}")
        return _completed_operation_response(
            request,
            f"已清理孤儿记录「{bot.name}」并释放额度",
            "/channels#orphan-bots",
            ok=True,
        )
    finally:
        db.close()


@router.post("/bots/batch-toggle")
async def batch_toggle_bots_action(request: Request, action: str = Form(...)):
    enforce_role(request, "ops")
    db = get_session()
    try:
        form = await request.form()
        bot_ids = [int(value) for value in form.getlist("bot_ids") if str(value).isdigit()]
        if not bot_ids:
            return RedirectResponse(url="/bots?notice=" + quote("请先选择至少一个机器人"), status_code=303)

        bots = db.scalars(select(Bot).where(Bot.id.in_(bot_ids), Bot.deleted_at.is_(None))).all()
        enabled = action == "enable"
        for bot in bots:
            bot.is_enabled = enabled
            bot.status = "running" if enabled else "stopped"
        db.commit()
        record_audit(db, "bot.batch-toggle", "bot", detail=f"action={action}, count={len(bots)}")
        message = f"已批量{'启用' if enabled else '停用'} {len(bots)} 个机器人"
        return RedirectResponse(url="/bots?notice=" + quote(message), status_code=303)
    finally:
        db.close()


@router.post("/bots/{bot_id}/edit")
async def edit_bot_action(
    request: Request,
    bot_id: int,
    name: str = Form(...),
    description: str = Form(""),
):
    enforce_role(request, "ops")
    db = get_session()
    try:
        bot = get_bot(db, bot_id)
        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found")
        cleaned_name = name.strip()
        if not cleaned_name:
            return RedirectResponse(
                url=f"/bots/{bot_id}?notice=" + quote("机器人名称不能为空") + "&tone=danger",
                status_code=303,
            )
        duplicate_id = db.scalar(select(Bot.id).where(Bot.name == cleaned_name, Bot.id != bot_id))
        if duplicate_id is not None:
            return RedirectResponse(
                url=f"/bots/{bot_id}?notice=" + quote("机器人名称已存在，请换一个名称") + "&tone=danger",
                status_code=303,
            )
        try:
            update_bot(db, bot, BotUpdate(name=cleaned_name, description=description))
        except IntegrityError:
            db.rollback()
            return RedirectResponse(
                url=f"/bots/{bot_id}?notice=" + quote("机器人名称已存在，请换一个名称") + "&tone=danger",
                status_code=303,
            )
        record_audit(db, "bot.update", "bot", bot.id, f"更新机器人 {bot.name}")
        return RedirectResponse(url=f"/bots/{bot_id}?notice=" + quote("机器人资料已更新"), status_code=303)
    finally:
        db.close()


@router.post("/bots/{bot_id}/toggle")
async def toggle_bot_action(request: Request, bot_id: int):
    enforce_role(request, "ops")
    db = get_session()
    try:
        bot = get_bot(db, bot_id)
        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found")
        toggle_bot(db, bot)
        record_audit(db, "bot.toggle", "bot", bot.id, f"enabled={bot.is_enabled}")
        return RedirectResponse(url=f"/bots/{bot_id}", status_code=303)
    finally:
        db.close()


@router.post("/bots/{bot_id}/status-check")
async def check_bot_status_action(request: Request, bot_id: int):
    enforce_role(request, "ops")
    db = get_session()
    try:
        await _require_operation_csrf(db, request)
        bot = get_bot(db, bot_id)
        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found")
        status, message = run_bot_status_check(db, bot)
        record_health_check(
            db,
            "status-check",
            "bot",
            status,
            message,
            target_id=bot.id,
            details={"bot": bot.name},
        )
        if status != "running":
            create_alert(db, "bot-health", f"机器人 {bot.name} 状态异常", message, related_type="bot", related_id=bot.id)
        record_audit(db, "bot.status-check", "bot", bot.id, message)
        return _completed_operation_response(request, message, f"/bots/{bot_id}", ok=status == "running")
    finally:
        db.close()


@router.post("/bots/{bot_id}/delete")
async def delete_bot_action(request: Request, bot_id: int, confirmation_name: str = Form("")):
    enforce_role(request, "admin")
    db = get_session()
    try:
        bot = get_bot(db, bot_id)
        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found")
        expected_name = (bot.name or "").strip()
        submitted_name = (confirmation_name or "").strip()
        if not expected_name or submitted_name != expected_name:
            message = quote(f"删除失败：请输入机器人名称 {expected_name} 进行确认")
            return RedirectResponse(url=f"/bots/{bot_id}?notice={message}&tone=danger", status_code=303)
        name = bot.name
        delete_bot(db, bot)
        record_audit(db, "bot.delete", "bot", bot_id, f"删除机器人 {name}")
        return RedirectResponse(url="/bots?notice=机器人已删除", status_code=303)
    finally:
        db.close()
