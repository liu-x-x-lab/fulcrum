"""租户顶栏主导航与「更多」溢出收纳单测。"""

from __future__ import annotations

import pytest

from app.web.tenant_navigation import build_tenant_navigation


def test_primary_and_secondary_nav_split_and_nav_items_compatibility() -> None:
    nav = build_tenant_navigation("/dashboard")
    primary = nav["primary_nav_items"]
    secondary = nav["secondary_nav_items"]
    all_items = nav["nav_items"]

    assert [item["label"] for item in primary] == ["总览", "群管理", "好友", "消息", "插件", "账号接入"]
    assert [item["href"] for item in primary] == ["/dashboard", "/chatrooms", "/contacts", "/messages", "/plugins", "/channels"]

    assert [item["label"] for item in secondary] == ["媒体库", "朋友圈", "积分"]
    assert [item["href"] for item in secondary] == ["/media", "/moments", "/points"]

    assert nav["secondary_nav_active"] is False
    assert primary[0]["active"] is True
    assert all_items == [*primary, *secondary]


@pytest.mark.parametrize(
    ("path", "expected_label"),
    [
        ("/media", "媒体库"),
        ("/media/123", "媒体库"),
        ("/moments", "朋友圈"),
        ("/moments/feed", "朋友圈"),
        ("/points", "积分"),
        ("/points/rules", "积分"),
    ],
)
def test_secondary_nav_active_for_overflow_routes(path: str, expected_label: str) -> None:
    nav = build_tenant_navigation(path)
    assert nav["secondary_nav_active"] is True
    assert not any(item["active"] for item in nav["primary_nav_items"])
    active_secondary = [item["label"] for item in nav["secondary_nav_items"] if item["active"]]
    assert active_secondary == [expected_label]


@pytest.mark.parametrize("path", ["/dashboard", "/chatrooms", "/channels/2/chatrooms/5", "/contacts", "/messages", "/plugins", "/channels"])
def test_primary_routes_do_not_activate_secondary_nav(path: str) -> None:
    nav = build_tenant_navigation(path)
    assert nav["secondary_nav_active"] is False
    assert any(item["active"] for item in nav["primary_nav_items"])
