"""交付包自检：DDL 可在 PostgreSQL 方言下编译、迁移版本文件完整。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from crm.db import Base
from crm import models  # noqa: F401  注册 metadata

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "0001_crm_memberships.py"


def compiled_ddl() -> str:
    dialect = postgresql.dialect()
    parts: list[str] = []
    for table in Base.metadata.sorted_tables:
        parts.append(str(CreateTable(table).compile(dialect=dialect)))
        for index in sorted(table.indexes, key=lambda item: item.name or ""):
            parts.append(str(CreateIndex(index).compile(dialect=dialect)))
    return "\n".join(parts)


def test_all_four_tables_registered():
    assert set(Base.metadata.tables) == {
        "companies",
        "contracts",
        "crm_memberships",
        "crm_membership_status_logs",
    }


def test_postgres_ddl_has_membership_constraints():
    ddl = compiled_ddl()
    assert "CREATE TABLE crm_memberships" in ddl
    assert "ck_crm_memberships_date_range" in ddl
    assert "ck_crm_memberships_fee_non_negative" in ddl
    assert "ck_crm_memberships_seat_non_negative" in ddl
    assert "membership_tier" in ddl
    assert "membership_status" in ddl
    assert "start_date <= end_date" in ddl
    assert "annual_fee_fen >= 0" in ddl


def test_postgres_ddl_has_multi_tenant_indexes():
    ddl = compiled_ddl()
    assert "ix_crm_memberships_org_status" in ddl
    assert "ix_crm_memberships_org_end_date" in ddl
    assert "ix_crm_membership_status_logs_membership" in ddl


def test_migration_file_defines_upgrade_and_downgrade():
    spec = importlib.util.spec_from_file_location("migration_2816", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    assert module.revision == "2816a1_memberships"
    assert module.down_revision is None
    assert callable(module.upgrade)
    assert callable(module.downgrade)
