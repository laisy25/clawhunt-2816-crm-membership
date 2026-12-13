"""CRM 会籍：企业 / 合同最小对象、会籍与人工状态审计

Revision ID: 2816a1_memberships
Revises:
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "2816a1_memberships"
down_revision = None
branch_labels = None
depends_on = None

ORGANIZATION_COLUMNS = [
    sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
    sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
]

STATUS_VALUES = "'pending','active','expiring','suspended','expired','terminated'"
TIER_VALUES = "'standard','premium','strategic','flex'"
CONTRACT_VALUES = "'draft','active','expired','terminated'"
ACTION_VALUES = "'suspend','resume','terminate'"


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        *ORGANIZATION_COLUMNS,
    )
    op.create_index("ix_companies_org_id", "companies", ["org_id"])
    op.create_index("ix_companies_deleted_at", "companies", ["deleted_at"])

    op.create_table(
        "contracts",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("company_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contract_no", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        *ORGANIZATION_COLUMNS,
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], name="fk_contracts_company_id"),
        sa.CheckConstraint(f"status IN ({CONTRACT_VALUES})", name="contract_status"),
    )
    op.create_index("ix_contracts_org_id", "contracts", ["org_id"])
    op.create_index("ix_contracts_company_id", "contracts", ["company_id"])
    op.create_index("ix_contracts_deleted_at", "contracts", ["deleted_at"])

    op.create_table(
        "crm_memberships",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("company_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contract_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tier", sa.String(length=16), nullable=False),
        sa.Column("seat_count", sa.Integer(), nullable=False),
        sa.Column("annual_fee_fen", sa.BigInteger(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suspend_reason", sa.String(length=500), nullable=True),
        sa.Column("terminated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("terminate_reason", sa.Text(), nullable=True),
        *ORGANIZATION_COLUMNS,
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], name="fk_crm_memberships_company_id"),
        sa.ForeignKeyConstraint(["contract_id"], ["contracts.id"], name="fk_crm_memberships_contract_id"),
        sa.CheckConstraint("start_date <= end_date", name="ck_crm_memberships_date_range"),
        sa.CheckConstraint("annual_fee_fen >= 0", name="ck_crm_memberships_fee_non_negative"),
        sa.CheckConstraint("seat_count >= 0", name="ck_crm_memberships_seat_non_negative"),
        sa.CheckConstraint(f"tier IN ({TIER_VALUES})", name="membership_tier"),
        sa.CheckConstraint(f"status IN ({STATUS_VALUES})", name="membership_status"),
    )
    op.create_index("ix_crm_memberships_org_id", "crm_memberships", ["org_id"])
    op.create_index("ix_crm_memberships_company_id", "crm_memberships", ["company_id"])
    op.create_index("ix_crm_memberships_contract_id", "crm_memberships", ["contract_id"])
    op.create_index("ix_crm_memberships_status", "crm_memberships", ["status"])
    op.create_index("ix_crm_memberships_end_date", "crm_memberships", ["end_date"])
    op.create_index("ix_crm_memberships_deleted_at", "crm_memberships", ["deleted_at"])
    op.create_index("ix_crm_memberships_org_status", "crm_memberships", ["org_id", "status"])
    op.create_index("ix_crm_memberships_org_end_date", "crm_memberships", ["org_id", "end_date"])

    op.create_table(
        "crm_membership_status_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("membership_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("from_status", sa.String(length=16), nullable=False),
        sa.Column("to_status", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=True),
        *ORGANIZATION_COLUMNS,
        sa.ForeignKeyConstraint(
            ["membership_id"], ["crm_memberships.id"], name="fk_crm_membership_status_logs_membership_id"
        ),
        sa.CheckConstraint(f"action IN ({ACTION_VALUES})", name="membership_manual_action"),
        sa.CheckConstraint(f"from_status IN ({STATUS_VALUES})", name="ck_status_log_from_status"),
        sa.CheckConstraint(f"to_status IN ({STATUS_VALUES})", name="ck_status_log_to_status"),
    )
    op.create_index("ix_crm_membership_status_logs_org_id", "crm_membership_status_logs", ["org_id"])
    op.create_index("ix_crm_membership_status_logs_deleted_at", "crm_membership_status_logs", ["deleted_at"])
    op.create_index(
        "ix_crm_membership_status_logs_membership",
        "crm_membership_status_logs",
        ["membership_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("crm_membership_status_logs")
    op.drop_table("crm_memberships")
    op.drop_table("contracts")
    op.drop_table("companies")
