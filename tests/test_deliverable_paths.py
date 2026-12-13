"""交付物路径自检：工单列出的两个交付物都能按路径直接导入。"""

from __future__ import annotations


def test_derive_is_importable_from_validation_module():
    """工单把 derive_membership_status 与 crm/validation/membership.py 并列，两处都要能导入。"""

    from crm.domain.status import derive_membership_status as from_domain
    from crm.validation.membership import derive_membership_status as from_validation

    assert from_validation is from_domain


def test_validation_package_reexports_status_helpers():
    from crm.validation import allowed_actions_for, derive_status_from_dates

    assert callable(allowed_actions_for)
    assert callable(derive_status_from_dates)
