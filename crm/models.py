"""ORM 模型：会籍、它依赖的企业 / 合同，以及人工操作审计。

本单只落 4 张表：companies / contracts / crm_memberships / crm_membership_status_logs。
合同审批、企业主数据属其他工单，本单只读它们的最小字段（company_id、status）。
业务表统一字段：id(UUID) / org_id / site_id / created_at / created_by / updated_at / deleted_at。
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from crm.db import Base


class UTCDateTime(TypeDecorator):
    """跨 PG/SQLite 一致的 UTC 时间列：写入转 UTC，读出补回 UTC。"""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):  # noqa: ANN001
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        if dialect.name == "sqlite":
            return value.replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect):  # noqa: ANN001
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class ContractStatus(str, enum.Enum):
    draft = "draft"
    active = "active"
    expired = "expired"
    terminated = "terminated"


class MembershipTier(str, enum.Enum):
    standard = "standard"
    premium = "premium"
    strategic = "strategic"
    flex = "flex"


class MembershipStatus(str, enum.Enum):
    """会籍状态。terminated / suspended 是人工状态，派生函数不覆盖。"""

    pending = "pending"
    active = "active"
    expiring = "expiring"
    suspended = "suspended"
    expired = "expired"
    terminated = "terminated"


class ManualAction(str, enum.Enum):
    suspend = "suspend"
    resume = "resume"
    terminate = "terminate"


def _enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """非原生枚举 + CHECK 约束：PG/SQLite 行为一致，库层也挡住脏值。

    ``length=16`` 必须与迁移文件的 ``String(16)`` 对齐：不显式给长度时 SQLAlchemy
    按最长成员算 VARCHAR 宽度（tier=9、status=10），``create_all`` 与 Alembic 迁移
    两条建表路径在真 PG 上会建出不同宽度的列，``alembic check`` 报 6 处 type drift。
    """

    return Enum(
        enum_cls,
        name=name,
        length=16,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda cls: [member.value for member in cls],
    )


class OrgScopedMixin:
    """统一列：租户、站点、创建/更新时间、软删除。"""

    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)


class Company(OrgScopedMixin, Base):
    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class Contract(OrgScopedMixin, Base):
    """合同最小对象：本单只读 company_id 与 status 做归属/状态校验。"""

    __tablename__ = "contracts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", name="fk_contracts_company_id"), nullable=False, index=True
    )
    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ContractStatus] = mapped_column(_enum(ContractStatus, "contract_status"), nullable=False)


class Membership(OrgScopedMixin, Base):
    """会籍：日期区间 + 档位 + 席位 + 年费（分）+ 派生状态。"""

    __tablename__ = "crm_memberships"
    __table_args__ = (
        CheckConstraint("start_date <= end_date", name="ck_crm_memberships_date_range"),
        CheckConstraint("annual_fee_fen >= 0", name="ck_crm_memberships_fee_non_negative"),
        CheckConstraint("seat_count >= 0", name="ck_crm_memberships_seat_non_negative"),
        Index("ix_crm_memberships_org_status", "org_id", "status"),
        Index("ix_crm_memberships_org_end_date", "org_id", "end_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", name="fk_crm_memberships_company_id"), nullable=False, index=True
    )
    # 合同可选：为空表示尚未挂合同；非空时必须通过归属与状态校验。
    contract_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contracts.id", name="fk_crm_memberships_contract_id"), nullable=True, index=True
    )
    tier: Mapped[MembershipTier] = mapped_column(_enum(MembershipTier, "membership_tier"), nullable=False)
    seat_count: Mapped[int] = mapped_column(Integer, nullable=False)
    annual_fee_fen: Mapped[int] = mapped_column(BigInteger, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    status: Mapped[MembershipStatus] = mapped_column(
        _enum(MembershipStatus, "membership_status"), nullable=False, index=True
    )
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    suspended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # 与 terminate_reason 一致用 Text：SQLite 不校验 VARCHAR 长度、PostgreSQL 校验，
    # 若这里保留 String(500)，同一个 600 字 reason 在测试库成功、在生产库 422，属方言漂移。
    suspend_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    terminated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    terminate_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class MembershipStatusLog(OrgScopedMixin, Base):
    """人工状态操作审计：每次 suspend/resume/terminate 追加一条，不覆盖历史。"""

    __tablename__ = "crm_membership_status_logs"
    __table_args__ = (Index("ix_crm_membership_status_logs_membership", "membership_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    membership_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("crm_memberships.id", name="fk_crm_membership_status_logs_membership_id"),
        nullable=False,
    )
    action: Mapped[ManualAction] = mapped_column(_enum(ManualAction, "membership_manual_action"), nullable=False)
    # 同一张表里两个 CHECK 不能同名：PostgreSQL 会在 CREATE TABLE 时报
    # DuplicateObject（SQLite 不校验，所以只有真 PG 才暴露）。名字与迁移文件保持一致。
    from_status: Mapped[MembershipStatus] = mapped_column(
        _enum(MembershipStatus, "ck_status_log_from_status"), nullable=False
    )
    to_status: Mapped[MembershipStatus] = mapped_column(
        _enum(MembershipStatus, "ck_status_log_to_status"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)


__all__ = [
    "Company",
    "Contract",
    "ContractStatus",
    "ManualAction",
    "Membership",
    "MembershipStatus",
    "MembershipStatusLog",
    "MembershipTier",
    "UTCDateTime",
]
