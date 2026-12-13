"""字段校验：日期区间、1 天–60 个月、档位席位、年费、合同归属（验收 4 的校验侧）。"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from crm.errors import ApiError
from crm.models import ContractStatus, MembershipTier
from crm.validation.membership import (
    MembershipFields,
    add_months,
    term_bounds,
    term_day_count,
    validate_membership_fields,
)

D = date
COMPANY = uuid.UUID("dddddddd-0000-4000-8000-00000000000a")
CONTRACT_OK = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000a1")


class FakeContract:
    def __init__(self, company_id, status, contract_id=CONTRACT_OK):
        self.id = contract_id
        self.company_id = company_id
        self.status = status


def fields(**overrides) -> MembershipFields:
    values = {
        "company_id": COMPANY,
        "tier": MembershipTier.standard,
        "seat_count": 2,
        "annual_fee_fen": 120_000,
        "start_date": D(2026, 1, 1),
        "end_date": D(2026, 12, 31),
        "contract_id": None,
    }
    values.update(overrides)
    return MembershipFields(**values)


def lookup(mapping):
    return lambda contract_id: mapping.get(contract_id)


def code_of(exc: ApiError) -> str:
    return exc.code


# ---------- 日期与期限 ----------


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (D(2026, 6, 1), D(2026, 5, 31)),
        (D(2026, 12, 31), D(2026, 1, 1)),
        (D(2026, 6, 15), D(2026, 6, 14)),
    ],
)
def test_start_after_end_rejected(start, end):
    with pytest.raises(ApiError) as info:
        validate_membership_fields(fields(start_date=start, end_date=end))
    assert info.value.status == 422
    assert info.value.code == "CRM_MEMBERSHIP_DATE_RANGE"
    assert info.value.details["start_date"] == str(start)


def test_same_day_is_one_day_term():
    validate_membership_fields(fields(start_date=D(2026, 6, 15), end_date=D(2026, 6, 15)))
    assert term_day_count(D(2026, 6, 15), D(2026, 6, 15)) == 1


@pytest.mark.parametrize(
    ("start", "end"),
    [
        # 60 个月整（跨闰年与月末夹取）：合法
        (D(2026, 1, 31), D(2031, 1, 30)),
        (D(2024, 2, 29), D(2029, 2, 28)),
        (D(2026, 6, 15), D(2031, 6, 14)),
    ],
)
def test_term_of_exactly_sixty_months_accepted(start, end):
    validate_membership_fields(fields(start_date=start, end_date=end))
    assert term_day_count(start, end) >= 1


@pytest.mark.parametrize(
    ("start", "end"),
    [
        # 超过 60 个月：拒绝
        (D(2026, 1, 31), D(2031, 1, 31)),
        (D(2024, 2, 29), D(2029, 3, 1)),
        (D(2026, 1, 1), D(2035, 1, 1)),
    ],
)
def test_term_beyond_sixty_months_rejected(start, end):
    with pytest.raises(ApiError) as info:
        validate_membership_fields(fields(start_date=start, end_date=end))
    assert info.value.status == 422
    assert info.value.code == "CRM_MEMBERSHIP_TERM_RANGE"
    assert info.value.details["term_days"] == term_day_count(start, end)


def test_add_months_clamps_to_month_end():
    assert add_months(D(2026, 1, 31), 1) == D(2026, 2, 28)
    assert add_months(D(2024, 1, 31), 1) == D(2024, 2, 29)
    assert add_months(D(2026, 3, 31), 1) == D(2026, 4, 30)
    assert add_months(D(2026, 1, 15), 60) == D(2031, 1, 15)


# ---------- 档位与席位 ----------


@pytest.mark.parametrize("tier", [MembershipTier.standard, MembershipTier.premium, MembershipTier.strategic])
def test_fixed_seat_tiers_require_at_least_one_seat(tier):
    with pytest.raises(ApiError) as info:
        validate_membership_fields(fields(tier=tier, seat_count=0))
    assert info.value.status == 422
    assert info.value.code == "CRM_MEMBERSHIP_SEAT_COUNT"
    validate_membership_fields(fields(tier=tier, seat_count=1))


def test_flex_tier_allows_zero_seat():
    validate_membership_fields(fields(tier=MembershipTier.flex, seat_count=0))
    validate_membership_fields(fields(tier=MembershipTier.flex, seat_count=12))


def test_negative_seat_count_rejected_for_any_tier():
    for tier in (MembershipTier.standard, MembershipTier.flex):
        with pytest.raises(ApiError) as info:
            validate_membership_fields(fields(tier=tier, seat_count=-1))
        assert info.value.code == "CRM_MEMBERSHIP_SEAT_COUNT"


# ---------- 年费（分） ----------


@pytest.mark.parametrize("fee", [-1, -100_000])
def test_negative_annual_fee_rejected(fee):
    with pytest.raises(ApiError) as info:
        validate_membership_fields(fields(annual_fee_fen=fee))
    assert info.value.code == "CRM_MEMBERSHIP_FEE_INVALID"
    assert info.value.details["annual_fee_fen"] == fee


def test_zero_annual_fee_is_allowed():
    validate_membership_fields(fields(annual_fee_fen=0))


@pytest.mark.parametrize("fee", [True, False, 12.5, "120000"])
def test_non_integer_fee_rejected(fee):
    with pytest.raises(ApiError) as info:
        validate_membership_fields(fields(annual_fee_fen=fee))
    assert info.value.code == "CRM_MEMBERSHIP_FEE_INVALID"


# ---------- 合同归属与状态 ----------


@pytest.mark.parametrize("status", [ContractStatus.draft, ContractStatus.active])
def test_contract_draft_or_active_accepted(status):
    validate_membership_fields(
        fields(contract_id=CONTRACT_OK),
        contract_lookup=lookup({CONTRACT_OK: FakeContract(COMPANY, status)}),
    )


@pytest.mark.parametrize("status", [ContractStatus.terminated, ContractStatus.expired])
def test_contract_status_not_allowed(status):
    with pytest.raises(ApiError) as info:
        validate_membership_fields(
            fields(contract_id=CONTRACT_OK),
            contract_lookup=lookup({CONTRACT_OK: FakeContract(COMPANY, status)}),
        )
    assert info.value.status == 422
    assert info.value.code == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"
    assert info.value.details["reason"] == "status_not_allowed"


def test_contract_of_other_company_rejected():
    other_company = uuid.UUID("dddddddd-0000-4000-8000-00000000000b")
    with pytest.raises(ApiError) as info:
        validate_membership_fields(
            fields(contract_id=CONTRACT_OK),
            contract_lookup=lookup({CONTRACT_OK: FakeContract(other_company, ContractStatus.active)}),
        )
    assert info.value.code == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"
    assert info.value.details["reason"] == "company_mismatch"


def test_missing_contract_rejected():
    with pytest.raises(ApiError) as info:
        validate_membership_fields(fields(contract_id=CONTRACT_OK), contract_lookup=lookup({}))
    assert info.value.code == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"
    assert info.value.details["reason"] == "not_found"


def test_no_contract_skips_contract_rules():
    validate_membership_fields(fields(contract_id=None), contract_lookup=lookup({}))
