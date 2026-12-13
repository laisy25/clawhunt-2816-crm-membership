"""独立标准答案（S2-CRM-019）。

本模块**不 import** 被测实现（不 import crm.*），只按工单文字用另一套写法
重算期望值：

- ``expected_status``：日期派生（人工状态优先 → pending → expired → expiring → active）；
- ``expected_validation``：五类校验的固定顺序与 422 code；
- ``expected_allowed``：各状态允许的人工动作；
- ``expected_action``：一次人工动作的期望 HTTP 状态、code 与结果状态。

用途：``scripts/oracle_check.py`` 用随机输入调接口，再拿本模块重算的标准答案逐条对账，
避免"用例和实现一起写错"。任何一条对不上即视为交付不合格。
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta


# ---------------------------------------------------------------- 日期与期限


def _days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def add_months_clamped(day: date, months: int) -> date:
    """按月加日期并夹取月末（1/31 + 1 月 → 2/28）。"""

    index = day.month - 1 + months
    year = day.year + index // 12
    month = index % 12 + 1
    return date(year, month, min(day.day, _days_in_month(year, month)))


def max_end_date(start: date, max_months: int = 60) -> date:
    """期限上限（含当天）：60 个月周年日；若被夹取，周年日本身就是最后一天。"""

    anniversary = add_months_clamped(start, max_months)
    if anniversary.day == start.day:
        return anniversary - timedelta(days=1)
    return anniversary


def term_days(start: date, end: date) -> int:
    return (end - start).days + 1


# ---------------------------------------------------------------- 校验规则

DATE_RANGE = "CRM_MEMBERSHIP_DATE_RANGE"
TERM_RANGE = "CRM_MEMBERSHIP_TERM_RANGE"
SEAT_COUNT = "CRM_MEMBERSHIP_SEAT_COUNT"
FEE_INVALID = "CRM_MEMBERSHIP_FEE_INVALID"
CONTRACT_MISMATCH = "CRM_MEMBERSHIP_CONTRACT_MISMATCH"
STRUCTURAL = "CRM_VALIDATION_ERROR"

FIXED_SEAT_TIERS = frozenset({"standard", "premium", "strategic"})
CONTRACT_OK_STATUSES = frozenset({"draft", "active"})


@dataclass(frozen=True)
class Contract:
    company_id: str
    status: str


def expected_validation(
    *,
    tier: str,
    seat_count: object,
    annual_fee_fen: object,
    start: date,
    end: date,
    company_id: str,
    contract_id: str | None,
    contracts: dict[str, Contract],
) -> str | None:
    """按固定顺序返回第一个错误 code；合法返回 None。"""

    if start > end:
        return DATE_RANGE
    if term_days(start, end) < 1 or end > max_end_date(start):
        return TERM_RANGE
    if int(seat_count) < 0 or (tier in FIXED_SEAT_TIERS and int(seat_count) < 1):
        return SEAT_COUNT
    if isinstance(annual_fee_fen, bool) or not isinstance(annual_fee_fen, int) or annual_fee_fen < 0:
        return FEE_INVALID
    if contract_id is not None:
        contract = contracts.get(contract_id)
        if contract is None:
            return CONTRACT_MISMATCH
        if contract.company_id != company_id:
            return CONTRACT_MISMATCH
        if contract.status not in CONTRACT_OK_STATUSES:
            return CONTRACT_MISMATCH
    return None


# ---------------------------------------------------------------- 状态派生

ALLOWED = {
    "pending": ["terminate"],
    "active": ["suspend", "terminate"],
    "expiring": ["suspend", "terminate"],
    "suspended": ["resume", "terminate"],
    "expired": [],
    "terminated": [],
}


def expected_allowed(status: str) -> list[str]:
    return list(ALLOWED[status])


def expected_status(
    start: date,
    end: date,
    today: date,
    expiring_days: int = 30,
    current: str = "active",
) -> str:
    """先判人工状态，再按日期；顺序本身是业务规则。"""

    if current in ("terminated", "suspended"):
        return current
    if today < start:
        return "pending"
    if today > end:
        return "expired"
    if (end - today).days <= expiring_days:
        return "expiring"
    return "active"


def expected_action(
    *,
    status: str,
    action: str,
    reason: str | None,
    start: date,
    end: date,
    today: date,
    expiring_days: int = 30,
) -> tuple[int, str | None, str]:
    """返回 (http_status, code, 期望结果状态)。"""

    allowed = expected_allowed(status)
    if action not in allowed:
        return 409, "CRM_MEMBERSHIP_INVALID_ACTION", status
    if action == "terminate" and not (reason or "").strip():
        return 422, "CRM_MEMBERSHIP_REASON_REQUIRED", status
    if action == "suspend":
        return 200, None, "suspended"
    if action == "resume":
        return 200, None, expected_status(start, end, today, expiring_days)
    return 200, None, "terminated"


__all__ = [
    "CONTRACT_MISMATCH",
    "Contract",
    "DATE_RANGE",
    "FEE_INVALID",
    "SEAT_COUNT",
    "STRUCTURAL",
    "TERM_RANGE",
    "add_months_clamped",
    "expected_action",
    "expected_allowed",
    "expected_status",
    "expected_validation",
    "max_end_date",
    "term_days",
]
