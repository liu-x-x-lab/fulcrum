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


@pytest.mark.parametrize("path", ["/tenant/ai", "/tenant/ai-providers", "/tenant/ai-providers/12"])
def test_ai_assistant_nav_merges_providers_and_highlights_legacy_paths(path: str) -> None:
    nav = build_tenant_navigation(path)
    account_labels = [item["label"] for item in nav["account_nav_items"]]
    section_labels = [item["label"] for item in nav["section_nav_items"]]
    assert "AI 供应商" not in account_labels
    assert "AI 供应商" not in section_labels
    assert "AI 助手" in account_labels and "AI 助手" in section_labels
    account_ai = next(item for item in nav["account_nav_items"] if item["label"] == "AI 助手")
    section_ai = next(item for item in nav["section_nav_items"] if item["label"] == "AI 助手")
    assert account_ai["href"] == "/tenant/ai" and account_ai["active"] is True
    assert section_ai["href"] == "/tenant/ai" and section_ai["active"] is True


def test_onboarding_nav_is_isolated_from_billing() -> None:
    nav_ob = build_tenant_navigation("/account/onboarding")
    active_account = [item["label"] for item in nav_ob["account_nav_items"] if item["active"]]
    assert active_account == ["新手引导"]
    assert nav_ob["section_nav_items"] == []

    for billing_path in ("/account/billing", "/account/orders", "/account/orders/1"):
        nav_bill = build_tenant_navigation(billing_path)
        active_account = [item["label"] for item in nav_bill["account_nav_items"] if item["active"]]
        assert active_account == ["套餐与订单"]
        assert len(nav_bill["section_nav_items"]) == 2
