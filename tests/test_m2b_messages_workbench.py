"""M2-B 消息中心真工作台后端契约单测：/messages/thread、未读基线、读写权限与订阅只读拦截。"""

from __future__ import annotations

from app.core.time import now_shanghai
from app.models.entities import Bot, Channel, Chatroom, Conversation, Message
from app.services.tenant_admin import TenantPolicyError
from app.web.messages import routes as msg_routes
from test_message_center import seeded  # noqa: F401
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


def test_messages_thread_returns_full_contract_and_no_store(seeded):
    client, ids, cid, mids, _csrf = seeded
    with ids["factory"]() as db:
        room = Chatroom(
            tenant_id=ids["alpha"],
            bot_id=ids["bot"],
            channel_id=ids["channel_id"],
            external_id="room@chatroom",
            name="测试群",
        )
        db.add(room)
        db.commit()
        room_id = int(room.id)

    resp = client.get(f"/messages/thread?conversation_id={cid}")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.json()
    assert body["ok"] is True
    assert body["conversation_id"] == cid
    assert body["display_name"] == "测试群"
    assert body["kind"] == "group" and body["kind_label"] == "群聊" and body["chat_type"] == "group"
    assert body["channel_type"] == "wechat_ipad"
    assert body["chatroom_href"] == f"/channels/{ids['channel_id']}/chatrooms/{room_id}"
    assert body["has_more"] is True
    assert client.get(f"/messages/count?conversation_id={cid}").json()["total"] == len(mids)
    assert body["can_send"] is True and body["readonly_reason"] == ""
    assert body["tenant_id"] == ids["alpha"]
    assert isinstance(body["capabilities"], dict)
    assert "wechat-message-row" in body["html"] and "第75条消息" in body["html"]

    # 不存在或跨租户会话统一 404
    assert client.get("/messages/thread?conversation_id=999999").status_code == 404
    with ids["factory"]() as db:
        foreign_bot = Bot(tenant_id=ids["beta"], name="乙机器人")
        db.add(foreign_bot)
        db.flush()
        foreign_ch = Channel(tenant_id=ids["beta"], bot_id=foreign_bot.id, name="乙号", channel_type="telegram")
        db.add(foreign_ch)
        db.flush()
        foreign_conv = Conversation(
            tenant_id=ids["beta"],
            bot_id=foreign_bot.id,
            channel_id=foreign_ch.id,
            channel_type="telegram",
            external_id="foreign-1",
            title="乙会话",
            chat_type="direct",
        )
        db.add(foreign_conv)
        db.commit()
        foreign_cid = int(foreign_conv.id)
    assert client.get(f"/messages/thread?conversation_id={foreign_cid}").status_code == 404


def test_messages_thread_hides_soft_deleted_channel_conversation(seeded):
    client, ids, cid, _mids, _csrf = seeded
    with ids["factory"]() as db:
        ch = db.get(Channel, ids["channel_id"])
        ch.deleted_at = now_shanghai()
        db.commit()
    assert client.get(f"/messages/thread?conversation_id={cid}").status_code == 404


def test_conversations_list_includes_latest_message_id_and_chat_type(seeded):
    client, _ids, cid, mids, _csrf = seeded
    resp = client.get("/messages/conversations")
    assert resp.status_code == 200
    items = resp.json()["conversations"]
    target = next(item for item in items if item["id"] == cid)
    assert target["latest_message_id"] == mids[-1]
    assert target["chat_type"] == "group"


def test_readonly_role_and_subscription_expired_block_send_and_revoke(seeded, monkeypatch):
    client, ids, cid, mids, _csrf = seeded

    # 1) 只读角色：GET /messages/thread 返回 can_send=False 与中文原因，且不含右键菜单无障碍文案
    _login(client, "readonly")
    ro_thread = client.get(f"/messages/thread?conversation_id={cid}").json()
    assert ro_thread["can_send"] is False
    assert "只读权限" in ro_thread["readonly_reason"]
    assert "右键或按 Shift + F10 打开操作菜单" not in ro_thread["html"]
    assert "msg-quick-actions" not in ro_thread["html"]

    # 2) 订阅到期：GET /messages 与 /messages/thread 降级只读，POST /send 与 /revoke 返回 403 JSON
    csrf = _login(client, "admin")

    def raise_expired(_principal):
        raise TenantPolicyError("tenant_expired")

    monkeypatch.setattr(msg_routes, "require_tenant_mutation_allowed", raise_expired)

    exp_thread = client.get(f"/messages/thread?conversation_id={cid}").json()
    assert exp_thread["can_send"] is False and "到期" in exp_thread["readonly_reason"]

    send_res = client.post("/messages/send", data={"conversation_id": cid, "content": "hi", "csrf_token": csrf})
    assert send_res.status_code == 403
    assert send_res.json()["ok"] is False and "到期" in send_res.json()["notice"]

    revoke_res = client.post(
        "/messages/revoke",
        data={"conversation_id": cid, "message_id": mids[-1], "csrf_token": csrf},
    )
    assert revoke_res.status_code == 403
    assert revoke_res.json()["ok"] is False and "到期" in revoke_res.json()["notice"]
