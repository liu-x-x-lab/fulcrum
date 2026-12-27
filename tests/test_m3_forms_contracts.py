"""M3 后端契约单测：好友备注异步 JSON、积分与跨群订阅只读拦截及前置可用群统计。"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

from app.models.entities import Channel, Chatroom, IpadFriend
from app.services.tenant_admin import TenantPolicyError
from app.web import group_relays as relays_module
from app.web import points as points_module
from app.web.chatrooms import directory as dir_module
from test_ipad_friend_remark import _protocol
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


def _raise_expired(_principal):
    raise TenantPolicyError("tenant_expired")


def test_completed_operation_response_merges_extra_and_keeps_redirect():
    from types import SimpleNamespace
    import json
    from app.web.shared.operations import _completed_operation_response

    fetch_req = SimpleNamespace(headers={"X-Requested-With": "fetch", "accept": ""}, query_params={})
    resp = _completed_operation_response(
        fetch_req, "备注已更新", "/contacts", ok=True, extra={"remark": "新备注", "notice": "备注已更新", "refresh": False}
    )
    body = json.loads(resp.body)
    assert body["ok"] is True and body["done"] is True
    assert body["remark"] == "新备注" and body["notice"] == "备注已更新" and body["refresh"] is False

    html_req = SimpleNamespace(
        headers={"accept": "text/html"},
        query_params={},
        url=SimpleNamespace(scheme="http", netloc="testserver"),
    )
    redirect = _completed_operation_response(html_req, "备注已更新", "/contacts", ok=True, extra={"refresh": False})
    assert redirect.status_code == 303 and urlsplit(redirect.headers["location"]).path == "/contacts"


def test_ipad_friend_remark_returns_extra_and_blocks_expired_subscription(provider_page_context, monkeypatch):
    client, ids = provider_page_context
    cid = ids["channel_id"]
    with ids["factory"]() as db:
        db.get(Channel, cid).adapter_config_json = '{"wxid":"owner"}'
        friend = IpadFriend(
            tenant_id=ids["alpha"],
            channel_id=cid,
            owner_wxid="owner",
            contact_external_id="peer",
            name="好友甲",
            remark="旧备注",
            display_name="旧备注",
        )
        db.add(friend)
        db.commit()
        fid = int(friend.id)
    _protocol(monkeypatch, "changed")
    csrf = _login(client, "operator")
    url = f"/channels/{cid}/wechat-ipad/friends/{fid}/remark"
    ok_res = client.post(
        url,
        data={"expected": "旧备注", "remark": "新备注", "csrf_token": csrf},
        headers={"X-Requested-With": "fetch", "X-CSRF-Token": csrf},
    )
    assert ok_res.status_code == 200
    body = ok_res.json()
    assert body["ok"] is True and body["remark"] == "新备注" and body["refresh"] is False
    assert body["notice"] == body["summary"]

    # 订阅到期：fetch 返回 403 JSON，普通表单返回 303 danger
    monkeypatch.setattr(dir_module, "require_tenant_mutation_allowed", _raise_expired)
    ro_json = client.post(
        url,
        data={"expected": "新备注", "remark": "越权改", "csrf_token": csrf},
        headers={"X-Requested-With": "fetch"},
    )
    assert ro_json.status_code == 403 and ro_json.json()["ok"] is False and "到期" in ro_json.json()["notice"]
    ro_form = client.post(url, data={"expected": "新备注", "remark": "越权改", "csrf_token": csrf}, follow_redirects=False)
    assert ro_form.status_code == 303 and parse_qs(urlsplit(ro_form.headers["location"]).query)["tone"] == ["danger"]


def test_points_and_group_relays_expose_readonly_and_block_mutations(provider_page_context, monkeypatch):
    client, ids = provider_page_context
    with ids["factory"]() as db:
        ch = Channel(tenant_id=ids["alpha"], bot_id=ids["bot"], name="跨群号", channel_type="wechat_webridge", is_enabled=True)
        db.add(ch)
        db.flush()
        db.add(Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ch.id, external_id="r1@chatroom", name="群A", is_active=True))
        db.add(Chatroom(tenant_id=ids["alpha"], bot_id=ids["bot"], channel_id=ch.id, external_id="r2@chatroom", name="群B", is_active=False))
        db.commit()

    captured_relays = []
    orig_relay_render = relays_module.render
    monkeypatch.setattr(
        relays_module,
        "render",
        lambda req, tpl, **ctx: (captured_relays.append(ctx) or orig_relay_render(req, tpl, **ctx)),
    )
    captured_points = []
    orig_points_render = points_module.render
    monkeypatch.setattr(
        points_module,
        "render",
        lambda req, tpl, **ctx: (captured_points.append(ctx) or orig_points_render(req, tpl, **ctx)),
    )

    csrf = _login(client, "operator")
    assert client.get("/chatrooms/relays?new=1").status_code == 200
    assert captured_relays[-1]["usable_group_count"] == 2
    assert captured_relays[-1]["active_usable_group_count"] == 1
    assert captured_relays[-1]["can_edit"] is True and captured_relays[-1]["subscription_readonly"] is False

    assert client.get("/points").status_code == 200
    assert captured_points[-1]["can_edit"] is True and captured_points[-1]["subscription_readonly"] is False

    # 订阅到期后，两页均降级只读，且全部写路由拦截
    monkeypatch.setattr(points_module, "require_tenant_mutation_allowed", _raise_expired)
    monkeypatch.setattr(relays_module, "require_tenant_mutation_allowed", _raise_expired)

    assert client.get("/points").status_code == 200
    assert captured_points[-1]["can_edit"] is False and captured_points[-1]["subscription_readonly"] is True
    p_res = client.post("/points/adjust", data={"group_id": "r1@chatroom", "user_id": "u1", "amount": "10", "csrf_token": csrf}, follow_redirects=False)
    assert p_res.status_code == 303 and "到期" in unquote(parse_qs(urlsplit(p_res.headers["location"]).query)["notice"][0])
    p_json = client.post(
        "/points/adjust",
        data={"group_id": "r1@chatroom", "user_id": "u1", "amount": "10", "csrf_token": csrf},
        headers={"X-Requested-With": "fetch"},
    )
    assert p_json.status_code == 403 and "到期" in p_json.json()["notice"]

    assert client.get("/chatrooms/relays?new=1").status_code == 200
    assert captured_relays[-1]["can_edit"] is False and captured_relays[-1]["subscription_readonly"] is True
    r_create = client.post("/chatrooms/relays", data={"name": "测试房间", "csrf_token": csrf}, follow_redirects=False)
    assert r_create.status_code == 303 and parse_qs(urlsplit(r_create.headers["location"]).query)["tone"] == ["danger"]
    r_toggle = client.post("/chatrooms/relays/1/toggle", json={"value": True}, headers={"X-CSRF-Token": csrf})
    assert r_toggle.status_code == 403 and "到期" in r_toggle.json()["notice"]
