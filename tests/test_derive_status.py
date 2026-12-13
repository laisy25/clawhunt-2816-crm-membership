"""derive_membership_status 参数化边界用例（验收 1）。

所有期望值直接写死日期，不从被测函数反推。
窗口 N=30，起始/结束日期都刻意跨月末，顺带覆盖月末夹取。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from crm.config import ConfigError, membership_expiring_days
from crm.domain.status import derive_membership_status, derive_status_from_dates
from crm.models import MembershipStatus

D = date


def stub(status, start, end):
    return SimpleNamespace(status=status, start_date=start, end_date=end)


@pytest.mark.parametrize(
    ("case", "status", "start_date", "end_date", "today", "expected"),
    [
        # 人工状态优先：日期再离谱也不覆盖
        ("terminated_stays_when_date_expired", MembershipStatus.terminated, D(2026, 1, 1), D(2026, 1, 31), D(2027, 6, 1), MembershipStatus.terminated),
        ("terminated_stays_when_date_pending", MembershipStatus.terminated, D(2026, 12, 1), D(2026, 12, 31), D(2026, 1, 1), MembershipStatus.terminated),
        ("suspended_stays_when_date_expired", MembershipStatus.suspended, D(2026, 1, 1), D(2026, 3, 31), D(2026, 6, 15), MembershipStatus.suspended),
        ("suspended_stays_before_start", MembershipStatus.suspended, D(2026, 12, 1), D(2027, 1, 31), D(2026, 6, 15), MembershipStatus.suspended),
        # pending：start 前一天是 pending，start 当天转 active
        ("pending_one_day_before_start", MembershipStatus.active, D(2026, 6, 16), D(2027, 6, 15), D(2026, 6, 15), MembershipStatus.pending),
        ("pending_far_before_start", MembershipStatus.expired, D(2026, 12, 1), D(2027, 11, 30), D(2026, 6, 15), MembershipStatus.pending),
        ("start_day_is_not_pending", MembershipStatus.pending, D(2026, 6, 15), D(2027, 6, 14), D(2026, 6, 15), MembershipStatus.active),
        # active / expiring 分界：距 end 第 31 天 active，第 30 天起 expiring
        ("thirty_first_day_before_end_is_active", MembershipStatus.active, D(2026, 1, 1), D(2026, 7, 16), D(2026, 6, 15), MembershipStatus.active),
        ("thirtieth_day_before_end_is_expiring", MembershipStatus.active, D(2026, 1, 1), D(2026, 7, 15), D(2026, 6, 15), MembershipStatus.expiring),
        ("twenty_ninth_day_before_end_is_expiring", MembershipStatus.active, D(2026, 1, 1), D(2026, 7, 14), D(2026, 6, 15), MembershipStatus.expiring),
        ("one_day_before_end_is_expiring", MembershipStatus.active, D(2026, 1, 1), D(2026, 6, 16), D(2026, 6, 15), MembershipStatus.expiring),
        # end 当天仍是 expiring，次日才是 expired
        ("end_day_is_expiring_not_expired", MembershipStatus.active, D(2026, 1, 1), D(2026, 6, 15), D(2026, 6, 15), MembershipStatus.expiring),
        ("day_after_end_is_expired", MembershipStatus.expiring, D(2026, 1, 1), D(2026, 6, 15), D(2026, 6, 16), MembershipStatus.expired),
        # 只有 terminated/suspended 是人工状态，expired 是派生值，会按日期重算
        ("derived_expired_recomputes_to_active", MembershipStatus.expired, D(2026, 1, 1), D(2026, 12, 31), D(2026, 6, 15), MembershipStatus.active),
        # 一年期正中：远离两端
        ("mid_term_active", MembershipStatus.pending, D(2026, 1, 1), D(2026, 12, 31), D(2026, 6, 15), MembershipStatus.active),
    ],
)
def test_derive_membership_status_boundaries(case, status, start_date, end_date, today, expected):
    assert derive_membership_status(stub(status, start_date, end_date), today) is expected, case


def test_derive_uses_thirty_day_window_by_default():
    """end 前第 30 天 expiring、第 31 天 active，恰由默认 N=30 决定。"""

    membership = stub(MembershipStatus.active, D(2026, 1, 1), D(2026, 7, 16))
    assert derive_membership_status(membership, D(2026, 6, 15)) is MembershipStatus.active
    membership.end_date = D(2026, 7, 15)
    assert derive_membership_status(membership, D(2026, 6, 15)) is MembershipStatus.expiring


def test_derive_reads_expiring_days_from_environment(monkeypatch):
    """N 由环境变量 CRM_MEMBERSHIP_EXPIRING_DAYS 控制。"""

    monkeypatch.setenv("CRM_MEMBERSHIP_EXPIRING_DAYS", "7")
    assert membership_expiring_days() == 7
    membership = stub(MembershipStatus.active, D(2026, 1, 1), D(2026, 6, 21))
    # 距 end 6 天 ≤ 7 → expiring；默认 30 也是 expiring，所以再取 8 天验证收紧
    assert derive_membership_status(membership, D(2026, 6, 15)) is MembershipStatus.expiring
    membership.end_date = D(2026, 6, 23)
    assert derive_membership_status(membership, D(2026, 6, 15)) is MembershipStatus.active


def test_explicit_expiring_days_overrides_environment(monkeypatch):
    monkeypatch.setenv("CRM_MEMBERSHIP_EXPIRING_DAYS", "7")
    membership = stub(MembershipStatus.active, D(2026, 1, 1), D(2026, 7, 15))
    assert derive_membership_status(membership, D(2026, 6, 15), expiring_days=30) is MembershipStatus.expiring
    assert derive_membership_status(membership, D(2026, 6, 15), expiring_days=3) is MembershipStatus.active


def test_invalid_environment_value_fails_fast(monkeypatch):
    monkeypatch.setenv("CRM_MEMBERSHIP_EXPIRING_DAYS", "thirty")
    with pytest.raises(ConfigError):
        membership_expiring_days()
    monkeypatch.setenv("CRM_MEMBERSHIP_EXPIRING_DAYS", "0")
    with pytest.raises(ConfigError):
        membership_expiring_days()


def test_derive_status_from_dates_is_the_resume_primitive():
    """resume 用纯日期派生，不受 suspended 原状态影响。"""

    assert derive_status_from_dates(D(2026, 1, 1), D(2026, 12, 31), D(2026, 12, 20), 30) is MembershipStatus.expiring
    assert derive_status_from_dates(D(2026, 1, 1), D(2026, 12, 31), D(2027, 1, 2), 30) is MembershipStatus.expired
    assert derive_status_from_dates(D(2026, 9, 1), D(2026, 12, 31), D(2026, 6, 15), 30) is MembershipStatus.pending
    assert derive_status_from_dates(D(2026, 1, 1), D(2026, 12, 31), D(2026, 6, 15), 30) is MembershipStatus.active
