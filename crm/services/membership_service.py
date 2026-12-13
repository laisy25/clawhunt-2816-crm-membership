"""会籍服务层：创建 / 读取 / 改期 / 人工状态操作。

关键约定：
- 创建与改期后**立即**调用 derive_membership_status 回写 status，不留给定时任务；
- 人工动作走同一张 ALLOWED_ACTIONS 表，非法动作抛 409 并带 allowed_actions；
- 每次人工动作追加一条审计日志（不覆盖历史）。
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from crm.clock import midnight_utc, now_utc
from crm.config import membership_expiring_days
from crm.deps import Principal
from crm.domain.status import (
    allowed_actions_for,
    as_status,
    derive_membership_status,
    derive_status_from_dates,
)
from crm.errors import (
    company_not_found,
    invalid_action,
    membership_not_found,
    reason_invalid,
    reason_required,
)
from crm.models import (
    Company,
    Contract,
    ManualAction,
    Membership,
    MembershipStatus,
    MembershipStatusLog,
)
from crm.schemas.membership import MembershipCreate, MembershipUpdate
from crm.validation.membership import MembershipFields, validate_membership_fields


def _get_company(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> Company:
    company = session.scalar(
        select(Company).where(
            Company.id == company_id,
            Company.org_id == org_id,
            Company.deleted_at.is_(None),
        )
    )
    if company is None:
        raise company_not_found(company_id)
    return company


def _contract_lookup(session: Session, org_id: uuid.UUID):
    """合同查询闭包：只在本 org、未软删除的合同里找。"""

    def lookup(contract_id: uuid.UUID) -> Contract | None:
        return session.scalar(
            select(Contract).where(
                Contract.id == contract_id,
                Contract.org_id == org_id,
                Contract.deleted_at.is_(None),
            )
        )

    return lookup


def get_membership(session: Session, org_id: uuid.UUID, membership_id: uuid.UUID) -> Membership:
    row = session.scalar(
        select(Membership).where(
            Membership.id == membership_id,
            Membership.org_id == org_id,
            Membership.deleted_at.is_(None),
        )
    )
    if row is None:
        raise membership_not_found(membership_id)
    return row


def _fields_of(row: Membership) -> MembershipFields:
    return MembershipFields(
        company_id=row.company_id,
        tier=row.tier,
        seat_count=row.seat_count,
        annual_fee_fen=row.annual_fee_fen,
        start_date=row.start_date,
        end_date=row.end_date,
        contract_id=row.contract_id,
    )


def create_membership(
    session: Session,
    principal: Principal,
    payload: MembershipCreate,
    today: date,
) -> Membership:
    """创建会籍：先校验、再按日期派生初始 status。"""

    _get_company(session, principal.org_id, payload.company_id)
    fields = MembershipFields(
        company_id=payload.company_id,
        tier=payload.tier,
        seat_count=payload.seat_count,
        annual_fee_fen=payload.annual_fee_fen,
        start_date=payload.start_date,
        end_date=payload.end_date,
        contract_id=payload.contract_id,
    )
    validate_membership_fields(fields, contract_lookup=_contract_lookup(session, principal.org_id))

    now = now_utc()
    row = Membership(
        id=uuid.uuid4(),
        org_id=principal.org_id,
        site_id=principal.site_id,
        company_id=payload.company_id,
        contract_id=payload.contract_id,
        tier=payload.tier,
        seat_count=payload.seat_count,
        annual_fee_fen=payload.annual_fee_fen,
        start_date=payload.start_date,
        end_date=payload.end_date,
        # 先落一个非人工状态占位，立即被派生结果覆盖。
        status=MembershipStatus.pending,
        created_at=now,
        created_by=principal.user_id,
        updated_at=now,
    )
    row.status = derive_membership_status(row, today)
    row.status_changed_at = now
    session.add(row)
    session.flush()
    return row


def update_membership(
    session: Session,
    principal: Principal,
    membership_id: uuid.UUID,
    payload: MembershipUpdate,
    today: date,
) -> Membership:
    """改会籍：合并显式字段 → 全量重校验 → 立即重新派生 status。"""

    row = get_membership(session, principal.org_id, membership_id)
    given = payload.model_fields_set

    if "contract_id" in given:
        row.contract_id = payload.contract_id
    if "tier" in given and payload.tier is not None:
        row.tier = payload.tier
    if "seat_count" in given and payload.seat_count is not None:
        row.seat_count = payload.seat_count
    if "annual_fee_fen" in given and payload.annual_fee_fen is not None:
        row.annual_fee_fen = payload.annual_fee_fen
    if "start_date" in given and payload.start_date is not None:
        row.start_date = payload.start_date
    if "end_date" in given and payload.end_date is not None:
        row.end_date = payload.end_date

    validate_membership_fields(_fields_of(row), contract_lookup=_contract_lookup(session, principal.org_id))

    # 改期后立即重算：人工状态（suspended/terminated）由派生函数原样保留。
    row.status = derive_membership_status(row, today)
    row.status_changed_at = now_utc()
    row.updated_at = row.status_changed_at
    session.flush()
    return row


def _clean_reason(reason: str | None, action: str) -> str | None:
    text = (reason or "").strip()
    if "\x00" in text:
        # PostgreSQL text 列拒收 \x00（SQLite 会照收），在应用层先统一挡掉，
        # 两个库都返回同一个 422 信封，而不是一边 200、一边走库层兜底。
        raise reason_invalid(action)
    return text or None


def apply_status_action(
    session: Session,
    principal: Principal,
    membership_id: uuid.UUID,
    action: str,
    reason: str | None,
    effective_date: date | None,
    today: date,
) -> Membership:
    """人工状态操作：suspend / resume / terminate。

    准入判断只依赖 ALLOWED_ACTIONS（与 409 的 details 同源）：
    pending → terminate；active/expiring → suspend, terminate；
    suspended → resume, terminate；expired/terminated → 无。
    """

    row = get_membership(session, principal.org_id, membership_id)
    current = as_status(row.status)
    allowed = allowed_actions_for(current)
    if action not in allowed:
        raise invalid_action(current, allowed)

    now = now_utc()
    eff_date = effective_date or today
    from_status = current
    cleaned = _clean_reason(reason, action)

    if action == ManualAction.suspend.value:
        row.status = MembershipStatus.suspended
        row.suspended_at = midnight_utc(eff_date)
        row.suspend_reason = cleaned
    elif action == ManualAction.resume.value:
        # 恢复后重新按当天日期派生，而不是简单回到 active。
        row.status = derive_status_from_dates(row.start_date, row.end_date, today, membership_expiring_days())
        row.suspended_at = None
        row.suspend_reason = None
    else:  # terminate
        if cleaned is None:
            raise reason_required("terminate")
        row.status = MembershipStatus.terminated
        row.terminated_at = midnight_utc(eff_date)
        row.terminate_reason = cleaned

    row.status_changed_at = now
    row.updated_at = now
    session.add(
        MembershipStatusLog(
            id=uuid.uuid4(),
            org_id=principal.org_id,
            site_id=principal.site_id,
            membership_id=row.id,
            action=ManualAction(action),
            from_status=from_status,
            to_status=row.status,
            reason=cleaned,
            effective_date=eff_date,
            created_at=now,
            created_by=principal.user_id,
            updated_at=now,
        )
    )
    session.flush()
    return row


def list_status_logs(session: Session, org_id: uuid.UUID, membership_id: uuid.UUID) -> list[MembershipStatusLog]:
    """审计日志按时间正序返回，供工作台时间线展示。"""

    get_membership(session, org_id, membership_id)
    rows = session.scalars(
        select(MembershipStatusLog)
        .where(
            MembershipStatusLog.membership_id == membership_id,
            MembershipStatusLog.org_id == org_id,
            MembershipStatusLog.deleted_at.is_(None),
        )
        .order_by(MembershipStatusLog.created_at, MembershipStatusLog.id)
    ).all()
    return list(rows)


__all__ = [
    "apply_status_action",
    "create_membership",
    "get_membership",
    "list_status_logs",
    "update_membership",
]
