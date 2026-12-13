"""会籍状态派生（S2-CRM-019 核心纯函数）。

``derive_membership_status(membership, today)`` 不查库、不写库、不读请求上下文：
只看 ``status`` / ``start_date`` / ``end_date``，因此接口、创建、改期、日终批量刷新
（另一单）四处调用得到的口径完全一致。

判定顺序（与工单文字一致，顺序本身是业务规则）：
1. terminated / suspended 是人工状态，原样返回，不被日期覆盖；
2. today < start_date            → pending
3. today > end_date              → expired
4. end_date - today ≤ N 天        → expiring（N 取 CRM_MEMBERSHIP_EXPIRING_DAYS，默认 30）
5. 其余                          → active

「不超过 N 天」含当天：end_date 当天仍是 expiring，end_date 次日才是 expired。
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Protocol

from crm.config import membership_expiring_days
from crm.models import MembershipStatus

MANUAL_STATUSES = frozenset({MembershipStatus.terminated, MembershipStatus.suspended})

# 各状态允许的人工动作：409 的 details.allowed_actions 直接由它生成，
# 与 apply_action 的准入判断共用同一份表，避免两处规则漂移。
ALLOWED_ACTIONS: dict[MembershipStatus, tuple[str, ...]] = {
    MembershipStatus.pending: ("terminate",),
    MembershipStatus.active: ("suspend", "terminate"),
    MembershipStatus.expiring: ("suspend", "terminate"),
    MembershipStatus.suspended: ("resume", "terminate"),
    MembershipStatus.expired: (),
    MembershipStatus.terminated: (),
}


class MembershipLike(Protocol):
    """派生函数只要求这三个属性；ORM 行与测试替身都满足。"""

    status: Any
    start_date: date
    end_date: date


def as_status(value: Any) -> MembershipStatus:
    """把 str / 枚举统一成 MembershipStatus。"""

    return value if isinstance(value, MembershipStatus) else MembershipStatus(getattr(value, "value", value))


def derive_status_from_dates(
    start_date: date,
    end_date: date,
    today: date,
    expiring_days: int,
) -> MembershipStatus:
    """纯日期派生（不含人工状态），resume 之后重新派生时也用它。"""

    if today < start_date:
        return MembershipStatus.pending
    if today > end_date:
        return MembershipStatus.expired
    if (end_date - today).days <= expiring_days:
        return MembershipStatus.expiring
    return MembershipStatus.active


def derive_membership_status(
    membership: MembershipLike,
    today: date,
    *,
    expiring_days: int | None = None,
) -> MembershipStatus:
    """按工单顺序派生会籍状态。

    参数 expiring_days 为空时读环境变量 CRM_MEMBERSHIP_EXPIRING_DAYS（默认 30）；
    日终批量刷新建议显式传入 Settings.expiring_days，避免与接口读到不同快照。
    """

    status = as_status(membership.status)
    if status in MANUAL_STATUSES:
        return status
    threshold = membership_expiring_days() if expiring_days is None else int(expiring_days)
    return derive_status_from_dates(membership.start_date, membership.end_date, today, threshold)


def allowed_actions_for(status: Any) -> list[str]:
    """当前状态允许的人工动作（确定性顺序，便于前端渲染按钮）。"""

    return list(ALLOWED_ACTIONS.get(as_status(status), ()))


def allowed_actions_any(statuses: Iterable[Any]) -> list[str]:
    """批量场景：多个状态共有的动作（本单用于文档/测试，接口不用）。"""

    sets = [set(ALLOWED_ACTIONS.get(as_status(item), ())) for item in statuses]
    if not sets:
        return []
    return sorted(set.intersection(*sets))


__all__ = [
    "ALLOWED_ACTIONS",
    "MANUAL_STATUSES",
    "MembershipLike",
    "allowed_actions_for",
    "as_status",
    "derive_membership_status",
    "derive_status_from_dates",
]
