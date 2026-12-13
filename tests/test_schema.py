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


def test_constraint_names_are_unique_per_table():
    """PostgreSQL 要求同一张表的约束名唯一，SQLite 不校验。

    `crm_membership_status_logs` 的 from_status / to_status 若共用同一个枚举名，
    `Base.metadata.create_all` 在真 PG 上会直接 DuplicateObject（create_all 是
    README 里本地起服务的路径），因此这里在元数据层面锁住。
    """

    for table in Base.metadata.sorted_tables:
        names = [constraint.name for constraint in table.constraints if constraint.name]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        assert not duplicates, f"{table.name} 约束名重复: {duplicates}"

    log_table = Base.metadata.tables["crm_membership_status_logs"]
    check_names = {constraint.name for constraint in log_table.constraints if constraint.name}
    assert "ck_status_log_from_status" in check_names
    assert "ck_status_log_to_status" in check_names


def test_enum_columns_use_migration_varchar_width():
    """create_all 与 Alembic 迁移两条建表路径的枚举列宽度必须一致（VARCHAR(16)）。

    迁移文件写的是 ``String(16)``；SQLAlchemy 的 ``Enum(native_enum=False)`` 若不给
    ``length``，会按最长成员生成 VARCHAR(9)/VARCHAR(10)。两条路径因此产生不同 DDL，
    ``alembic check`` 在真 PG 上报 6 处 type drift（复核时实测）。这里在 DDL 层锁住。
    """

    ddl = compiled_ddl()
    for declaration in (
        "tier VARCHAR(16)",
        "status VARCHAR(16)",
        "action VARCHAR(16)",
        "from_status VARCHAR(16)",
        "to_status VARCHAR(16)",
    ):
        assert declaration in ddl, f"DDL 缺少 {declaration}"


def test_migration_file_defines_upgrade_and_downgrade():
    spec = importlib.util.spec_from_file_location("migration_2816", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    assert module.revision == "2816a1_memberships"
    assert module.down_revision is None
    assert callable(module.upgrade)
    assert callable(module.downgrade)
