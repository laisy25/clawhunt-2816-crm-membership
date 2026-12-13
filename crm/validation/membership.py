"""会籍字段校验（S2-CRM-019）。

与 ORM 解耦：入参是 ``MembershipFields`` 值对象，合同归属通过 ``contract_lookup``
回调查询，便于单测直接构造、也便于批量刷新复用同一套规则。

校验顺序固定（先报第一个错，code 稳定，前端只认 code）：
1. start_date ≤ end_date                     → CRM_MEMBERSHIP_DATE_RANGE
2. 期限 1 天 ≤ 期限 ≤ 60 个月                  → CRM_MEMBERSHIP_TERM_RANGE
3. 档位与席位（standard/premium/strategic ≥1，flex 允许 0）→ CRM_MEMBERSHIP_SEAT_COUNT
4. annual_fee_fen 非负整数（分）                → CRM_MEMBERSHIP_FEE_INVALID
5. 合同归属与状态（同企业 + draft/active）        → CRM_MEMBERSHIP_CONTRACT_MISMATCH
"""

from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Protocol

from crm.errors import (
    ApiError,
    contract_mismatch,
    date_range_invalid,
    fee_invalid,
    seat_count_invalid,
    term_out_of_range,
)
from crm.models import ContractStatus, MembershipTier

# 交付物里 `derive_membership_status` 与 crm/validation/membership.py 同列，
# 因此在验证模块重导出，评审方按工单路径 `from crm.validation.membership import derive_membership_status`
# 可直接取到；实现仍留在 crm/domain/status.py，保持纯函数与 ORM 校验解耦。
from crm.domain.status import (  # noqa: E402  重导出
    allowed_actions_for,
    derive_membership_status,
    derive_status_from_dates,
)


MIN_TERM_DAYS = 1
MAX_TERM_MONTHS = 60
# 列类型上界：annual_fee_fen 是 BIGINT，seat_count 是 INTEGER。
# 超出上界的入参在应用层就拒绝成 422，不能漏到 INSERT 才由驱动抛错（那是 500）。
MAX_FEE_FEN = 2**63 - 1
MAX_SEAT_COUNT = 2**31 - 1
SEAT_REQUIRED_TIERS = frozenset({MembershipTier.standard, MembershipTier.premium, MembershipTier.strategic})
CONTRACT_ALLOWED_STATUSES = frozenset({ContractStatus.draft, ContractStatus.active})


class ContractLike(Protocol):
    """合同只需这三个字段；生产直接用 ORM 行，测试用轻量对象。"""

    id: Any
    company_id: Any
    status: Any


ContractLookup = Callable[[uuid.UUID], "ContractLike | None"]


def add_months(day: date, months: int) -> date:
    """按月加日期，月末夹取（1/31 + 1 月 → 2/28 或 2/29）。

    越界（结果早于 0001-01-01 或晚于 9999-12-31）抛 ValueError，绝不返回
    一个溢出后的幽灵日期；调用方 ``term_bounds`` 会把越界解释成「日历末日」。
    """

    total = day.month - 1 + months
    year = day.year + total // 12
    month = total % 12 + 1
    if not date.min.year <= year <= date.max.year:
        raise ValueError(f"日期越界：{day.isoformat()} 加 {months} 个月得到 {year}-{month:02d}")
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def term_day_count(start_date: date, end_date: date) -> int:
    """期限天数（含首尾）：当天开始当天结束算 1 天。"""

    return (end_date - start_date).days + 1


def term_bounds(start_date: date) -> tuple[date, date]:
    """期限允许的 end_date 区间：至少 1 天，最多 60 个月（end_date 含当天）。

    最短：end_date == start_date（当天开始当天结束 = 1 天）。
    最长：60 个月后的周年日的前一天；若周年日因月末夹取（如 2/29 → 2/28），
    这一天本身就是第 60 个月的最后一天，直接取它。

    起点贴近 date.max 时 60 个月窗口会超出日历范围（date 最大 9999-12-31）：
    此时上限取 date.max，不做无边界加法，也不让 OverflowError 变成 500。
    """

    try:
        anniversary = add_months(start_date, MAX_TERM_MONTHS)
    except ValueError:
        return start_date, date.max
    max_end = anniversary if anniversary.day != start_date.day else anniversary - timedelta(days=1)
    return start_date + timedelta(days=MIN_TERM_DAYS - 1), max_end


def to_half_open(start_date: date, end_date: date) -> tuple[date, date]:
    """把会籍的闭区间 ``[start_date, end_date]`` 换算成左闭右开 ``[start, end+1)``。

    会籍本身是「end_date 当天仍在期内」的闭区间语义（见 derive_membership_status），
    但排期、场地占用、合同重叠这类判定必须用左闭右开，否则相邻会籍的边界日会被
    重复计入。本函数只做换算，不改业务语义；``end_date == date.max`` 时日历上无法
    表示开区间上界，退化为 ``date.max``（调用方按「到日历末日」理解）。
    """

    if end_date >= date.max:
        return start_date, date.max
    return start_date, end_date + timedelta(days=1)




@dataclass(frozen=True)
class MembershipFields:
    """参与校验的会籍字段值对象（不依赖 ORM，可直接构造）。"""

    company_id: uuid.UUID | None
    tier: MembershipTier
    seat_count: int
    annual_fee_fen: Any
    start_date: date
    end_date: date
    contract_id: uuid.UUID | None = None


def _is_int(value: Any) -> bool:
    # bool 是 int 的子类，必须排除，否则 True/False 会被当成 1/0。
    return isinstance(value, int) and not isinstance(value, bool)


def validate_membership_fields(fields: MembershipFields, *, contract_lookup: ContractLookup | None = None) -> None:
    """校验会籍字段；不合法时抛 ApiError(422, 稳定 code)。"""

    start_date, end_date = fields.start_date, fields.end_date

    # 1) 日期区间
    if start_date > end_date:
        raise date_range_invalid(start_date, end_date)

    # 2) 期限 1 天 – 60 个月
    term_days = term_day_count(start_date, end_date)
    _, max_end = term_bounds(start_date)
    if term_days < MIN_TERM_DAYS or end_date > max_end:
        raise term_out_of_range(term_days, start_date, end_date)

    # 3) 档位与席位：三个固定席位档位至少 1；flex 允许 0（也可按需给非负值）
    tier = MembershipTier(fields.tier)
    if fields.seat_count < 0 or (tier in SEAT_REQUIRED_TIERS and fields.seat_count < 1):
        raise seat_count_invalid(tier, fields.seat_count)
    if fields.seat_count > MAX_SEAT_COUNT:
        # INTEGER 上界；超界若漏到库里会变成驱动异常（500），必须在应用层挡住。
        raise seat_count_invalid(tier, fields.seat_count, reason="too_large")

    # 4) 年费：非负整数（分），且不超过 BIGINT 上界
    if not _is_int(fields.annual_fee_fen) or fields.annual_fee_fen < 0:
        raise fee_invalid(fields.annual_fee_fen)
    if fields.annual_fee_fen > MAX_FEE_FEN:
        raise fee_invalid(fields.annual_fee_fen, reason="too_large")


    # 5) 合同归属与状态（contract_id 可空）
    if fields.contract_id is not None:
        if contract_lookup is None:
            raise contract_mismatch(fields.contract_id, "lookup_unavailable")
        contract = contract_lookup(fields.contract_id)
        if contract is None:
            raise contract_mismatch(fields.contract_id, "not_found")
        if fields.company_id is None or contract.company_id != fields.company_id:
            raise contract_mismatch(
                fields.contract_id,
                "company_mismatch",
                contract_status=getattr(contract, "status", None),
                company_id=contract.company_id,
            )
        if getattr(contract, "status", None) not in CONTRACT_ALLOWED_STATUSES:
            raise contract_mismatch(
                fields.contract_id,
                "status_not_allowed",
                contract_status=contract.status,
                company_id=contract.company_id,
            )


__all__ = [
    "CONTRACT_ALLOWED_STATUSES",
    "MAX_FEE_FEN",
    "MAX_SEAT_COUNT",
    "MAX_TERM_MONTHS",
    "MIN_TERM_DAYS",
    "MembershipFields",
    "SEAT_REQUIRED_TIERS",
    "add_months",
    "allowed_actions_for",
    "derive_membership_status",
    "derive_status_from_dates",
    "term_bounds",
    "term_day_count",
    "to_half_open",
    "validate_membership_fields",
]
