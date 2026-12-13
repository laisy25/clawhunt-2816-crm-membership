"""创建 / 改期接口：校验错误码、立即回写 status、档位席位（验收 4）、合同一致性。"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from tests.conftest import (
    COMPANY_A,
    CONTRACT_A_ACTIVE,
    CONTRACT_A_DRAFT,
    CONTRACT_A_TERMINATED,
    CONTRACT_B_ACTIVE,
    CONTRACT_FOREIGN_ACTIVE,
    OTHER_ORG,
    auth_headers,
    create_membership,
    membership_payload,
)

D = date


def post(env, payload, *, headers=None):
    return env.client.post("/api/crm/memberships", json=payload, headers=headers or auth_headers())


def patch(env, membership_id, payload, *, headers=None):
    return env.client.patch(
        f"/api/crm/memberships/{membership_id}", json=payload, headers=headers or auth_headers()
    )


# ---------- 创建时立即派生 status ----------


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("2026-01-01", "2026-12-31", "active"),
        ("2026-09-01", "2027-08-31", "pending"),
        ("2025-01-01", "2026-07-01", "expiring"),
        ("2025-01-01", "2025-12-31", "expired"),
        # 今天 2026-06-15：end 在 30 天后 → expiring；31 天后 → active
        ("2026-01-01", "2026-07-15", "expiring"),
        ("2026-01-01", "2026-07-16", "active"),
    ],
)
def test_create_derives_status_immediately(env, start, end, expected):
    body = create_membership(env, start_date=start, end_date=end)
    assert body["status"] == expected
    assert body["start_date"] == start
    assert body["end_date"] == end


def test_create_persists_derived_status(env):
    body = create_membership(env, start_date="2026-09-01", end_date="2027-08-31")
    row = env.membership(uuid.UUID(body["id"]))
    assert row.status.value == "pending"
    assert row.status_changed_at is not None


# ---------- 验收 4：档位与席位 ----------


def test_flex_tier_with_zero_seat_can_be_saved(env):
    body = create_membership(env, tier="flex", seat_count=0)
    assert body["seat_count"] == 0
    assert body["tier"] == "flex"


@pytest.mark.parametrize("tier", ["standard", "premium", "strategic"])
def test_fixed_seat_tier_with_zero_seat_returns_422(env, tier):
    response = post(env, membership_payload(tier=tier, seat_count=0))
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_SEAT_COUNT"
    assert body["details"] == {"tier": tier, "seat_count": 0}


def test_negative_seat_count_returns_422(env):
    response = post(env, membership_payload(tier="flex", seat_count=-2))
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_SEAT_COUNT"


# ---------- 日期与期限 ----------


def test_start_after_end_returns_422(env):
    response = post(env, membership_payload(start_date="2026-12-31", end_date="2026-01-01"))
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_DATE_RANGE"


def test_term_longer_than_sixty_months_returns_422(env):
    response = post(env, membership_payload(start_date="2026-01-01", end_date="2031-01-02"))
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_TERM_RANGE"


def test_single_day_membership_is_accepted(env):
    body = create_membership(env, start_date="2026-08-01", end_date="2026-08-01")
    assert body["start_date"] == body["end_date"]


# ---------- 年费 ----------


def test_negative_annual_fee_returns_422(env):
    response = post(env, membership_payload(annual_fee_fen=-1))
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_FEE_INVALID"


def test_float_annual_fee_returns_422(env):
    response = post(env, membership_payload(annual_fee_fen=100.5))
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_VALIDATION_ERROR"


# ---------- 合同归属与状态 ----------


@pytest.mark.parametrize("contract_key", [CONTRACT_A_DRAFT, CONTRACT_A_ACTIVE])
def test_draft_or_active_contract_of_same_company_accepted(env, contract_key):
    body = create_membership(env, contract_id=str(contract_key))
    assert body["contract_id"] == str(contract_key)


def test_terminated_contract_returns_422(env):
    response = post(env, membership_payload(contract_id=str(CONTRACT_A_TERMINATED)))
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"
    assert body["details"]["reason"] == "status_not_allowed"


def test_contract_of_another_company_returns_422(env):
    response = post(env, membership_payload(contract_id=str(CONTRACT_B_ACTIVE)))
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"
    assert body["details"]["reason"] == "company_mismatch"


def test_contract_of_another_org_returns_422(env):
    response = post(env, membership_payload(contract_id=str(CONTRACT_FOREIGN_ACTIVE)))
    assert response.status_code == 422
    assert response.json()["details"]["reason"] == "not_found"


# ---------- 改期后立即重新派生 ----------


def test_patch_dates_rederives_status(env):
    body = create_membership(env, start_date="2026-01-01", end_date="2026-12-31")
    assert body["status"] == "active"

    near_end = patch(env, body["id"], {"end_date": "2026-07-01"})
    assert near_end.status_code == 200, near_end.text
    assert near_end.json()["status"] == "expiring"

    extended = patch(env, body["id"], {"end_date": "2026-12-31"})
    assert extended.json()["status"] == "active"

    expired = patch(env, body["id"], {"end_date": "2026-06-14"})
    assert expired.json()["status"] == "expired"
    assert env.membership(uuid.UUID(body["id"])).status.value == "expired"


def test_patch_invalid_dates_keeps_original_row(env):
    body = create_membership(env)
    response = patch(env, body["id"], {"end_date": "2025-12-31"})
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_DATE_RANGE"
    row = env.membership(uuid.UUID(body["id"]))
    assert row.end_date == D(2026, 12, 31)
    assert row.status.value == "active"


def test_patch_tier_to_flex_with_zero_seat(env):
    body = create_membership(env)
    response = patch(env, body["id"], {"tier": "flex", "seat_count": 0})
    assert response.status_code == 200, response.text
    assert response.json()["tier"] == "flex"
    assert response.json()["seat_count"] == 0
    # 改回 fixed 档位但席位仍为 0 → 422
    response = patch(env, body["id"], {"tier": "standard"})
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_SEAT_COUNT"


def test_patch_contract_to_mismatch_returns_422(env):
    body = create_membership(env)
    response = patch(env, body["id"], {"contract_id": str(CONTRACT_B_ACTIVE)})
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"


def test_patch_can_clear_contract(env):
    body = create_membership(env, contract_id=str(CONTRACT_A_ACTIVE))
    response = patch(env, body["id"], {"contract_id": None})
    assert response.status_code == 200
    assert response.json()["contract_id"] is None


# ---------- 租户 / 权限 / 不存在 ----------


def test_get_membership_detail(env):
    body = create_membership(env)
    response = env.client.get(f"/api/crm/memberships/{body['id']}", headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["id"] == body["id"]


@pytest.mark.parametrize("path", ["/api/crm/memberships/{id}", "/api/crm/memberships/{id}/status-logs"])
def test_cross_org_access_returns_404(env, path):
    body = create_membership(env)
    other = auth_headers(org=OTHER_ORG)
    response = env.client.get(path.format(id=body["id"]), headers=other)
    assert response.status_code == 404
    assert response.json()["code"] == "CRM_MEMBERSHIP_NOT_FOUND"


def test_missing_identity_returns_401(env):
    response = env.client.post("/api/crm/memberships", json=membership_payload())
    assert response.status_code == 401
    assert response.json()["code"] == "CRM_UNAUTHENTICATED"


def test_create_requires_write_permission(env):
    read_only = auth_headers(permissions=("crm.membership.read",))
    response = post(env, membership_payload(), headers=read_only)
    assert response.status_code == 403
    assert response.json()["code"] == "CRM_PERMISSION_DENIED"


def test_unknown_company_returns_404(env):
    response = post(env, membership_payload(company_id=str(uuid.uuid4())))
    assert response.status_code == 404
    assert response.json()["code"] == "CRM_COMPANY_NOT_FOUND"
