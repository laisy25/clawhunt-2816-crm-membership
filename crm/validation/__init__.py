"""会籍字段校验入口，并重导出状态派生函数。

交付物同时要求 ``crm/validation/membership.py`` 与 ``derive_membership_status``，
因此这里重导出后者（实现仍在 crm/domain/status.py），两种导入路径等价：

    from crm.validation.membership import derive_membership_status
    from crm.domain.status import derive_membership_status
"""

from crm.validation.membership import (
    CONTRACT_ALLOWED_STATUSES,
    MAX_TERM_MONTHS,
    MIN_TERM_DAYS,
    MembershipFields,
    add_months,
    allowed_actions_for,
    derive_membership_status,
    derive_status_from_dates,
    term_bounds,
    term_day_count,
    validate_membership_fields,
)

__all__ = [
    "CONTRACT_ALLOWED_STATUSES",
    "MAX_TERM_MONTHS",
    "MIN_TERM_DAYS",
    "MembershipFields",
    "add_months",
    "allowed_actions_for",
    "derive_membership_status",
    "derive_status_from_dates",
    "term_bounds",
    "term_day_count",
    "validate_membership_fields",
]
