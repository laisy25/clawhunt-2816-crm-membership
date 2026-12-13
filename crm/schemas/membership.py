"""请求/响应模型：只做结构校验，业务规则统一交给 crm.validation。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from crm.models import ContractStatus, MembershipStatus, MembershipTier

StrictInt = Annotated[int, Field(strict=True)]


class MembershipCreate(BaseModel):
    """创建会籍。合同可不填；填了就走归属 + 状态校验。"""

    company_id: uuid.UUID
    contract_id: uuid.UUID | None = None
    tier: MembershipTier
    seat_count: StrictInt
    annual_fee_fen: StrictInt
    start_date: date
    end_date: date


class MembershipUpdate(BaseModel):
    """修改会籍：只更新显式给出的字段；contract_id 传 null 表示解绑。"""

    contract_id: uuid.UUID | None = None
    tier: MembershipTier | None = None
    seat_count: StrictInt | None = None
    annual_fee_fen: StrictInt | None = None
    start_date: date | None = None
    end_date: date | None = None


class StatusActionRequest(BaseModel):
    """人工状态操作：action 必填，reason 在 terminate 时必填，effective_date 默认当天。"""

    action: Literal["suspend", "resume", "terminate"]
    reason: str | None = None
    effective_date: date | None = None


class MembershipRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None
    company_id: uuid.UUID
    contract_id: uuid.UUID | None
    tier: MembershipTier
    seat_count: int
    annual_fee_fen: int
    start_date: date
    end_date: date
    status: MembershipStatus
    status_changed_at: datetime | None
    suspended_at: datetime | None
    suspend_reason: str | None
    terminated_at: datetime | None
    terminate_reason: str | None
    created_at: datetime
    updated_at: datetime


class StatusLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    membership_id: uuid.UUID
    action: str
    from_status: MembershipStatus
    to_status: MembershipStatus
    reason: str | None
    effective_date: date | None
    created_at: datetime


class ContractRead(BaseModel):
    """只读合同摘要，用于 README 对接说明与测试构造，不单独开接口。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    company_id: uuid.UUID
    contract_no: str
    status: ContractStatus


__all__ = [
    "ContractRead",
    "MembershipCreate",
    "MembershipRead",
    "MembershipUpdate",
    "StatusActionRequest",
    "StatusLogRead",
]
