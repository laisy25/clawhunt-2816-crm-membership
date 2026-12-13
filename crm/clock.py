"""时钟：统一 UTC，便于测试注入与「今天」口径统一。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone


def now_utc() -> datetime:
    """当前 UTC 时间。"""

    return datetime.now(timezone.utc)


def today_utc() -> date:
    """当前 UTC 日期（状态派生的默认「今天」）。"""

    return now_utc().date()


def ensure_utc(value: datetime) -> datetime:
    """把可能缺失 tzinfo 的时间按 UTC 解释（SQLite 等存储会丢 tz）。"""

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def midnight_utc(day: date) -> datetime:
    """人工操作的 effective_date 落库口径：当天 00:00:00Z。"""

    return datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)


def add_days(day: date, days: int) -> date:
    return day + timedelta(days=days)


__all__ = ["add_days", "ensure_utc", "midnight_utc", "now_utc", "today_utc"]
