"""CRM 会籍 HTTP 接口（S2-CRM-019）。

路由前缀 /api/crm/memberships：
  POST   ""                     创建（校验 + 立即派生 status）
  GET    "/{id}"                详情
  PATCH  "/{id}"                修改（改期后立即重新派生 status）
  POST   "/{id}/status"         人工状态操作 suspend / resume / terminate
  GET    "/{id}/status-logs"    人工操作审计时间线
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from crm.deps import DbSession, Principal, Today, require_permission
from crm.schemas.membership import (
    MembershipCreate,
    MembershipRead,
    MembershipUpdate,
    StatusActionRequest,
    StatusLogRead,
)
from crm.services import membership_service

router = APIRouter(prefix="/api/crm/memberships", tags=["crm-memberships"])

READ = "crm.membership.read"
WRITE = "crm.membership.write"
STATUS = "crm.membership.status"


@router.post("", response_model=MembershipRead, status_code=201, summary="创建会籍")
def create_membership(
    payload: MembershipCreate,
    principal: Annotated[Principal, Depends(require_permission(WRITE))],
    session: DbSession,
    today: Today,
) -> MembershipRead:
    row = membership_service.create_membership(session, principal, payload, today)
    session.commit()
    return MembershipRead.model_validate(row)


@router.get("/{membership_id}", response_model=MembershipRead, summary="会籍详情")
def get_membership(
    membership_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(READ))],
    session: DbSession,
) -> MembershipRead:
    row = membership_service.get_membership(session, principal.org_id, membership_id)
    return MembershipRead.model_validate(row)


@router.patch("/{membership_id}", response_model=MembershipRead, summary="修改会籍（改期后重新派生状态）")
def update_membership(
    membership_id: uuid.UUID,
    payload: MembershipUpdate,
    principal: Annotated[Principal, Depends(require_permission(WRITE))],
    session: DbSession,
    today: Today,
) -> MembershipRead:
    row = membership_service.update_membership(session, principal, membership_id, payload, today)
    session.commit()
    return MembershipRead.model_validate(row)


@router.post("/{membership_id}/status", response_model=MembershipRead, summary="人工状态操作")
def change_status(
    membership_id: uuid.UUID,
    payload: StatusActionRequest,
    principal: Annotated[Principal, Depends(require_permission(STATUS))],
    session: DbSession,
    today: Today,
) -> MembershipRead:
    row = membership_service.apply_status_action(
        session,
        principal,
        membership_id,
        payload.action,
        payload.reason,
        payload.effective_date,
        today,
    )
    session.commit()
    return MembershipRead.model_validate(row)


@router.get("/{membership_id}/status-logs", response_model=list[StatusLogRead], summary="人工操作审计")
def status_logs(
    membership_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission(READ))],
    session: DbSession,
) -> list[StatusLogRead]:
    rows = membership_service.list_status_logs(session, principal.org_id, membership_id)
    return [StatusLogRead.model_validate(row) for row in rows]


__all__ = ["router"]
