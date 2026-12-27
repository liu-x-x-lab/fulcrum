"""AI 助手「记忆管理」与每日 03:00 自动去噪整理契约单测（零 DB 迁移）。"""

from __future__ import annotations

import json
import threading
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from app.core.settings import settings
from app.core.time import SHANGHAI_TZ
from app.models.entities import Channel, Chatroom, ChatroomMember, IpadFriend
from app.services import ai_memory, ai_memory_dream, async_workers
from app.services.tenant_admin import TenantPolicyError
from app.web import tenant_admin as tenant_admin_module
from test_provider_node_pages import _login, provider_page_context  # noqa: F401


class _ManagerFakeHindsight(BaseHTTPRequestHandler):
    banks: dict[str, dict] = {}
    items: dict[str, list[dict]] = {}
    fail_delete: set[str] = set()
    fail_list: bool = False
    requests: list[tuple[str, str]] = []

    def log_message(self, *args) -> None:
        pass

    def _send(self, status: int, payload) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length)) if length else None

    def _route(self, method: str) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        type(self).requests.append((method, path))
        prefix = "/v1/default/banks"
        if method == "GET" and path == prefix:
            if type(self).fail_list:
                self._send(503, {"detail": "down"})
                return
            rows = list(type(self).banks.values())
            self._send(200, {"banks": rows, "total": len(rows)})
        elif method == "GET" and path.endswith("/memories/list"):
            if type(self).fail_list:
                self._send(503, {"detail": "down"})
                return
            bank = path[len(prefix) + 1 : -len("/memories/list")]
            all_items = type(self).items.get(bank, [])
            limit = int(query.get("limit", ["30"])[0])
            offset = int(query.get("offset", ["0"])[0])
            self._send(200, {"items": all_items[offset : offset + limit], "total": len(all_items)})
        elif method == "GET" and path.endswith("/stats"):
            bank = path[len(prefix) + 1 : -len("/stats")]
            self._send(200, {"total_nodes": len(type(self).items.get(bank, [])), "total_links": 0})
        elif method == "POST" and path.endswith("/memories"):
            body = self._body() or {}
            bank = path[len(prefix) + 1 : -len("/memories")]
            for entry in body.get("items") or []:
                type(self).items.setdefault(bank, []).append(
                    {
                        "id": f"curated-{len(type(self).items.get(bank, []))}",
                        "text": entry.get("content", ""),
                        "tags": entry.get("tags", []),
                        "date": entry.get("timestamp", ""),
                    }
                )
            self._send(200, {"success": True})
        elif method == "PUT" and path.startswith(prefix + "/"):
            self._send(200, {"ok": True})
        elif method == "DELETE" and "/memories/" in path:
            rest = path[len(prefix) + 1 :]
            bank, unit_id = rest.split("/memories/", 1)
            if unit_id in type(self).fail_delete:
                self._send(500, {"detail": "boom"})
                return
            current = type(self).items.get(bank, [])
            remaining = [it for it in current if it.get("id") != unit_id]
            if len(remaining) == len(current):
                self._send(404, {"detail": "not found"})
                return
            type(self).items[bank] = remaining
            self._send(200, {"success": True})
        elif method == "DELETE" and path.startswith(prefix + "/"):
            bank = path[len(prefix) + 1 :]
            type(self).banks.pop(bank, None)
            type(self).items.pop(bank, None)
            self._send(200, {"success": True})
        else:
            self._send(404, {"detail": "unknown"})

    def do_GET(self) -> None:  # noqa: N802
        self._route("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._route("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._route("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._route("DELETE")


@pytest.fixture()
def fake_hindsight(monkeypatch, tmp_path):
    _ManagerFakeHindsight.banks = {}
    _ManagerFakeHindsight.items = {}
    _ManagerFakeHindsight.fail_delete = set()
    _ManagerFakeHindsight.fail_list = False
    _ManagerFakeHindsight.requests = []
    server = HTTPServer(("127.0.0.1", 0), _ManagerFakeHindsight)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "hindsight_url", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(ai_memory, "is_component_enabled", lambda name: name == "hindsight")
    monkeypatch.setattr(ai_memory, "_down_until", 0.0)
    monkeypatch.setattr(ai_memory, "_ensured", set())
    monkeypatch.setattr(ai_memory_dream, "APP_ROOT", tmp_path)
    monkeypatch.setattr(ai_memory_dream, "_running_tenants", set())
    try:
        yield _ManagerFakeHindsight
    finally:
        server.shutdown()


def test_galaxy_graph_removed_and_component_gate_preserved(monkeypatch, fake_hindsight) -> None:
    assert not hasattr(ai_memory, "get_bank_graph")
    assert not hasattr(ai_memory_dream, "build_galaxy_payload")
    assert not hasattr(ai_memory_dream, "LINK_TYPE_LABELS")

    monkeypatch.setattr(ai_memory, "is_component_enabled", lambda name: False)
    assert ai_memory.is_configured() is False
    assert ai_memory.list_bank_summaries(1) is None


def test_noise_filter_and_delete_status_and_dream_schedule(fake_hindsight) -> None:
    assert ai_memory.is_noise_text("哈哈哈好的收到") is True
    assert ai_memory.is_noise_text("https://example.com/a/b/c") is True
    assert ai_memory.is_noise_text("下周一再看吧") is True
    assert ai_memory.is_noise_text("我长期负责后端架构并喜欢喝手冲咖啡") is False

    fake_hindsight.banks = {
        "t1-room1@chatroom": {"bank_id": "t1-room1@chatroom", "name": "核心群", "fact_count": 3, "updated_at": "2026-12-27T10:00:00+08:00"},
        "t2-other@chatroom": {"bank_id": "t2-other@chatroom", "name": "别家群", "fact_count": 1, "updated_at": "2026-12-27T10:00:00+08:00"},
    }
    fake_hindsight.items["t1-room1@chatroom"] = [
        {"id": "m1", "text": "wxid_alice 计划下个月部署新的后端服务并且长期偏好自动化测试", "date": "2026-12-27T09:00:00+08:00", "entities": ["后端服务", "自动化测试", "wxid_alice"]},
        {"id": "m2", "text": "wxid_alice 计划下个月部署新的后端服务并且长期偏好自动化测试", "date": "2026-12-26T09:00:00+08:00", "entities": ["后端服务", "自动化测试"]},
        {"id": "m-noise", "text": "哈哈", "date": "2026-12-01T09:00:00+08:00"},
    ]
    fake_hindsight.fail_delete.add("m-boom")

    summaries = ai_memory.list_bank_summaries(1)
    assert [b["bank_id"] for b in summaries] == ["t1-room1@chatroom"]
    assert ai_memory.delete_memory_unit_status("t1-room1@chatroom", "m-missing") == "not_found"
    assert ai_memory.delete_memory_unit_status("t1-room1@chatroom", "m-boom") == "error"
    assert ai_memory.get_bank_stats("t1-room1@chatroom")["total_nodes"] == 3

    # 并发防重锁
    ai_memory_dream._running_tenants.add(1)
    busy = ai_memory_dream.run_dream_for_tenant(1)
    assert busy["ok"] is False and busy["busy"] is True
    ai_memory_dream._running_tenants.clear()

    # 03:00 前不触发；03:00 后触发一次，同日不重复触发
    before_3 = datetime(2026, 12, 27, 2, 59, tzinfo=SHANGHAI_TZ)
    after_3 = datetime(2026, 12, 27, 3, 5, tzinfo=SHANGHAI_TZ)
    assert ai_memory_dream.run_if_due_for_tenant(1, now=before_3) is False
    assert ai_memory_dream.run_if_due_for_tenant(1, now=after_3) is True
    assert ai_memory_dream.run_if_due_for_tenant(1, now=after_3) is False

    summary = ai_memory_dream.latest_dream_summary(1, "t1-room1@chatroom")
    assert summary is not None and summary["trigger_label"] == "自动" and summary["pruned"] >= 1
    assert "2026-12-27 03:05" in summary["summary_text"] and "自动整理" in summary["summary_text"]
    assert ai_memory_dream.latest_dream_summary(1, "t1-unmatched@chatroom") is None

    # 历史条目命中：倒序找到较早一条包含该库的整理记录
    ai_memory_dream.save_dream_diary_entry(
        1,
        {
            "date": "2026-12-28",
            "executed_at": "2026-12-28 03:00:12",
            "trigger": "手动立即萃取",
            "total_scanned": 9,
            "total_pruned": 4,
            "total_promoted": 1,
            "banks": [{"bank_id": "t1-room2@chatroom", "scanned": 9, "pruned": 4, "promoted": 1}],
        },
    )
    older_hit = ai_memory_dream.latest_dream_summary(1, "t1-room1@chatroom")
    assert older_hit is not None and "2026-12-27 03:05" in older_hit["summary_text"] and older_hit["trigger_label"] == "自动"
    newer_hit = ai_memory_dream.latest_dream_summary(1, "t1-room2@chatroom")
    assert newer_hit is not None and "2026-12-28 03:00" in newer_hit["summary_text"] and newer_hit["pruned"] == 4


def test_localize_and_bank_cards_hide_all_wxids() -> None:
    labels = {
        "speaker_names": {"wxid_alice": "阿丽"},
        "group_names": {"123@chatroom": "研发核心群"},
        "channel_names": {"7": "主微信号"},
    }
    cards = ai_memory_dream.build_bank_cards(
        [
            {"bank_id": "t1-123@chatroom", "name": "123@chatroom", "fact_count": 5, "updated_at": "2026-12-27T11:00:00+08:00"},
            {"bank_id": "t1-ch7-direct", "name": "wxid_owner", "fact_count": 2, "updated_at": "2026-12-27T12:00:00+08:00"},
            {"bank_id": "t2-foreign@chatroom", "name": "外租户", "fact_count": 99, "updated_at": "2026-12-27T15:00:00+08:00"},
        ],
        tenant_id=1,
        labels=labels,
    )
    assert len(cards) == 2
    assert cards[0]["kind"] == "dm" and cards[0]["display_name"] == "主微信号 · 私聊"
    assert cards[1]["kind"] == "group" and cards[1]["display_name"] == "研发核心群"

    localized = ai_memory_dream.localize_memory_items(
        [
            {
                "id": "u1",
                "text": "wxid_alice 与 wxid_unknown99 讨论了部署计划 | Involving: wxid_alice, wxid_unknown99",
                "fact_type": "world",
                "entities": ["wxid_alice", "wxid_unknown99", "部署"],
                "date": "2026-12-27T08:30:00+08:00",
            }
        ],
        speaker_names={"wxid_alice": "阿丽"},
        query="部署",
    )
    assert len(localized) == 1
    assert "wxid_" not in localized[0]["text"]
    assert "Involving" not in localized[0]["text"]
    assert "「阿丽」" in localized[0]["text"] and "另一位群友" in localized[0]["text"]
    assert localized[0]["fact_type_label"] == "事实记忆"
    assert localized[0]["time_label"] == "2026-12-27 08:30"
    assert localized[0]["date_label"] == "2026-12-27 08:30"
    assert localized[0]["entities"] == ["阿丽", "部署"]

    no_time = ai_memory_dream.localize_memory_items(
        [{"id": "u2", "text": "没有时间的记忆条目测试文本"}],
        speaker_names={},
    )
    assert no_time[0]["time_label"] == "" and no_time[0]["date_label"] == "-"


def test_memory_manager_routes_security_and_contracts(provider_page_context, fake_hindsight, monkeypatch) -> None:
    client, ids = provider_page_context
    tid = ids["alpha"]
    cid = ids["channel_id"]
    with ids["factory"]() as db:
        ch = db.get(Channel, cid)
        ch.name = "客服主号"
        room = Chatroom(tenant_id=tid, bot_id=ids["bot"], channel_id=cid, external_id="1001@chatroom", name="VIP售后群", is_active=True)
        db.add(room)
        db.flush()
        db.add(ChatroomMember(tenant_id=tid, bot_id=ids["bot"], channel_id=cid, chatroom_id=room.id, member_external_id="wxid_member1", nickname="小王"))
        db.add(IpadFriend(tenant_id=tid, channel_id=cid, owner_wxid="owner", contact_external_id="wxid_friend1", name="老张", remark="张总", display_name="张总"))
        db.commit()

    bank = f"t{tid}-1001@chatroom"
    foreign_bank = f"t{ids['beta']}-9999@chatroom"
    fake_hindsight.banks = {
        bank: {"bank_id": bank, "name": bank, "fact_count": 2, "updated_at": "2026-12-27T10:00:00+08:00"},
        f"t{tid}-ch{cid}-direct": {"bank_id": f"t{tid}-ch{cid}-direct", "name": "direct", "fact_count": 1, "updated_at": "2026-12-27T09:00:00+08:00"},
        foreign_bank: {"bank_id": foreign_bank, "name": "外租户", "fact_count": 1, "updated_at": "2026-12-27T10:00:00+08:00"},
    }
    fake_hindsight.items[bank] = [
        {"id": "k1", "text": "wxid_member1 长期偏好每周五发布版本 | Involving: wxid_member1", "date": "2026-12-27T08:00:00+08:00", "fact_type": "world"},
        {"id": "k2", "text": "wxid_ghost 与 wxid_friend1 约定了季度复盘", "date": "2026-12-26T08:00:00+08:00", "fact_type": "opinion"},
    ]
    fake_hindsight.fail_delete.add("k-err")

    # 1) 旧路由 /tenant/ai/memory 303 重定向并透传 notice/tone
    _login(client, "readonly")
    legacy = client.get("/tenant/ai/memory?notice=hello&tone=success", follow_redirects=False)
    assert legacy.status_code == 303
    assert legacy.headers["location"] == "/tenant/ai?tab=memories&notice=hello&tone=success"

    # 2) GET /tenant/ai?tab=memories 正常渲染且不泄露 wxid_，非法 bank_id 自动回落
    page = client.get(f"/tenant/ai?tab=memories&bank_id={foreign_bank}")
    assert page.status_code == 200
    assert "wxid_member1" not in page.text and "wxid_ghost" not in page.text
    assert "VIP售后群" in page.text or "记忆管理" in page.text

    # 3) readonly 可读异步 items，跨租户 403，且携带 Cache-Control: no-store
    items_res = client.get(f"/tenant/ai/memories/items?bank_id={bank}&q=复盘")
    assert items_res.status_code == 200
    assert items_res.headers.get("cache-control") == "no-store"
    body = items_res.json()
    assert body["ok"] is True and body["matched"] == 1 and "「张总」" in body["items"][0]["text"] and "另一位群友" in body["items"][0]["text"]
    assert client.get(f"/tenant/ai/memories/items?bank_id={foreign_bank}").status_code == 403

    # 4) 写接口严格要求 tenant_admin
    assert client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "k1"}).status_code == 403
    assert client.post("/tenant/ai/memories/consolidate", data={"bank_id": bank}).status_code == 403

    # 5) tenant_admin + CSRF 删除与整理
    csrf = _login(client, "admin")
    assert client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "k1", "csrf_token": "bad"}).status_code == 403
    assert client.post("/tenant/ai/memories/items/delete", data={"bank_id": foreign_bank, "memory_id": "k1", "csrf_token": csrf}).status_code == 403
    assert client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "", "csrf_token": csrf}).status_code == 400

    del_ok = client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "k1"}, headers={"X-CSRF-Token": csrf})
    assert del_ok.status_code == 200 and del_ok.json()["already_deleted"] is False
    del_dup = client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "k1"}, headers={"X-CSRF-Token": csrf})
    assert del_dup.status_code == 200 and del_dup.json()["already_deleted"] is True
    del_err = client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "k-err"}, headers={"X-CSRF-Token": csrf})
    assert del_err.status_code == 502

    assert client.post("/tenant/ai/memories/consolidate", data={"bank_id": foreign_bank}, headers={"X-CSRF-Token": csrf}).status_code == 403
    cons = client.post("/tenant/ai/memories/consolidate", data={"bank_id": bank}, headers={"X-CSRF-Token": csrf})
    assert cons.status_code == 200 and cons.json()["ok"] is True and cons.json()["last_dream"]["trigger_label"] == "手动"

    # 6) 订阅只读态拦截写接口
    def raise_expired(_principal):
        raise TenantPolicyError("tenant_expired")

    monkeypatch.setattr(tenant_admin_module, "require_tenant_mutation_allowed", raise_expired)
    ro_del = client.post("/tenant/ai/memories/items/delete", data={"bank_id": bank, "memory_id": "k2"}, headers={"X-CSRF-Token": csrf})
    assert ro_del.status_code == 403 and "到期" in ro_del.json()["notice"]
    ro_cons = client.post("/tenant/ai/memories/consolidate", data={"bank_id": bank}, headers={"X-CSRF-Token": csrf})
    assert ro_cons.status_code == 403 and "到期" in ro_cons.json()["notice"]

    # 7) 首屏 list_bank_summaries 成功但 list_bank_memories 返回 None 时不误显 0 条空态
    orig_list_memories = ai_memory.list_bank_memories
    monkeypatch.setattr(ai_memory, "list_bank_memories", lambda *_a, **_kw: None)
    cnt, view = tenant_admin_module._load_memory_view(tid, {"speaker_names": {}, "group_names": {}, "channel_names": {}})
    assert cnt == 2
    assert view["available"] is True
    assert view["items"] == []
    assert view["items_error"] == "加载该会话记忆失败，请稍后重试"
    assert view["total"] == 2
    monkeypatch.setattr(ai_memory, "list_bank_memories", orig_list_memories)

    # 8) 清空记忆重定向回 ?tab=memories
    monkeypatch.setattr(tenant_admin_module, "require_tenant_mutation_allowed", lambda _p: None)
    cleared = client.post("/tenant/ai", data={"action": "clear_memory", "csrf_token": csrf}, follow_redirects=False)
    assert cleared.status_code == 303 and cleared.headers["location"].startswith("/tenant/ai?tab=memories&notice=")


def test_async_worker_mounts_dream_safely(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(async_workers, "_list_tenant_ids", lambda: [1, 2])
    monkeypatch.setattr(async_workers, "tenant_scope", lambda tid: _NullCtx())
    monkeypatch.setattr("app.services.ai_memory_digest.run_for_tenant", lambda: calls.append("digest"))

    def fake_dream(tid: int):
        calls.append(("dream", tid))
        if tid == 1:
            raise RuntimeError("boom")
        return True

    monkeypatch.setattr(ai_memory_dream, "run_if_due_for_tenant", fake_dream)
    async_workers._memory_digest_all_tenants()
    assert calls == ["digest", ("dream", 1), "digest", ("dream", 2)]


class _NullCtx:
    def __enter__(self):
        return None

    def __exit__(self, *args):
        return False
