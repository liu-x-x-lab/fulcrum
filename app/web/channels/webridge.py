"""微桥设备实时摘要、命令入口与旧后台路径 303 重定向兼容。"""

import json
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.services.crud import get_channel
from app.services.wechat_webridge.dashboard import build_webridge_live_summary
from app.services.wechat_webridge.service import enqueue_command
from app.web.auth_common import require_tenant_csrf
from app.web.shared.access import enforce_role, get_session
from app.web.shared.operations import (
    _completed_operation_response,
    _csrf_from_header,
    _queued_operation_response,
)


router = APIRouter()


def _mapped_account_tab(raw_tab: str) -> str:
    candidate = str(raw_tab or "").strip().lower()
    if candidate in {"groups", "contacts"}:
        return candidate
    return "overview"


@router.get("/channels/{channel_id}/wechat-webridge")
async def wechat_webridge_dashboard_page(
    request: Request,
    channel_id: int,
    tab: str = "contacts",
    keyword: str = "",
    page: int = 1,
    conversation_id: int = 0,
    sender: str = "",
):
    """微桥旧后台页已合并至账号单页工作台，保留 303 兼容并透传提示。"""

    enforce_role(request, "readonly")
    db = get_session()
    try:
        channel = get_channel(db, channel_id)
        if not channel or channel.channel_type != "wechat_webridge":
            raise HTTPException(status_code=404, detail="WeBridge channel not found")
    finally:
        db.close()
    params: dict[str, str] = {"tab": _mapped_account_tab(tab)}
    for key in ("notice", "tone"):
        value = request.query_params.get(key, "").strip()
        if value:
            params[key] = value
    return RedirectResponse(f"/channels/{channel_id}?{urlencode(params, quote_via=quote)}", status_code=303)


@router.get("/channels/{channel_id}/wechat-webridge/live")
async def wechat_webridge_live_summary(request: Request, channel_id: int):
    """顶部摘要的实时数据（只读 JSON），页面每 10 秒轮询一次。"""

    enforce_role(request, "readonly")
    db = get_session()
    try:
        channel = get_channel(db, channel_id)
        if not channel or channel.channel_type != "wechat_webridge":
            raise HTTPException(status_code=404, detail="WeBridge channel not found")
        return JSONResponse(build_webridge_live_summary(db, channel))
    finally:
        db.close()


@router.post("/channels/{channel_id}/wechat-webridge/command")
async def wechat_webridge_dashboard_command_action(
    request: Request,
    channel_id: int,
    command_name: str = Form(""),
    args_json: str = Form("{}"),
    csrf_token: str = Form(""),
):
    """从工作台直接发起好友、公众号、群组和成员同步命令。"""

    enforce_role(request, "ops")
    db = get_session()
    try:
        require_tenant_csrf(db, request, csrf_token or _csrf_from_header(request))
        channel = get_channel(db, channel_id)
        if not channel or channel.channel_type != "wechat_webridge":
            raise HTTPException(status_code=404, detail="WeBridge channel not found")
        try:
            args = json.loads(args_json or "{}")
        except json.JSONDecodeError:
            return _completed_operation_response(request, "参数 JSON 无效", f"/channels/{channel_id}", ok=False)
        if not isinstance(args, dict):
            return _completed_operation_response(request, "参数必须是 JSON 对象", f"/channels/{channel_id}", ok=False)
        # 无筛选的公众号同步走完整分页入口，通用命令桥仍保留用户指定的查询范围。
        if command_name == "official_accounts" and not args:
            from app.services.wechat_webridge import official_accounts

            job = official_accounts.request_sync(db, channel, force=True)
            if job is None:
                raise ValueError("请先完成账号接入并启用渠道")
        else:
            job = enqueue_command(db, channel, command_name=command_name, args=args)
        db.commit()
        return _queued_operation_response(request, db, channel, [job], f"/channels/{channel_id}")
    except ValueError as exc:
        return _completed_operation_response(request, str(exc), f"/channels/{channel_id}", ok=False)
    finally:
        db.close()
