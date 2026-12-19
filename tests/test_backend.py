"""后端契约 + AC2–AC4 落库验证（本轮返工重点）。

同一套用例由 `CRM_TEST_DATABASE_URL` 决定跑在哪：

- 设置后：**全部**用例（含 AC2–AC4 接口测试）跑在真实 PostgreSQL 16 上；
  会话启动已执行 Alembic `upgrade head`，这里的用例再核对一次版本与库中数据。
- 未设置：回退 SQLite（每用例临时文件库），本文件断言 SQLite 分支同样成立。

因此无论哪种后端，本文件都 100% 执行、不 skip；PG16 模式下它直接证明接口测试
确实落在了 PG 的库表上（不是「PG 只核对了派生函数」）。
"""

from __future__ import annotations

import os
import uuid
from datetime import timedelta

from sqlalchemy import inspect, select, text

from crm.models import Membership, MembershipStatus, MembershipStatusLog
from tests.conftest import (
    HEAD_REVISION,
    PG_URL_ENV,
    TODAY,
    active_backend,
    auth_headers,
    create_membership,
    membership_payload,
)

EXPECTED_TABLES = {"companies", "contracts", "crm_memberships", "crm_membership_status_logs"}


def _pg_mode() -> bool:
    return bool((os.environ.get(PG_URL_ENV) or "").strip())


def test_active_backend_matches_configuration(env):
    """配置了 CRM_TEST_DATABASE_URL 就必须真跑在 PostgreSQL 16 上；否则是 SQLite。"""

    info = active_backend()
    engine = env.app.state.engine
    assert engine is not None
    assert engine.dialect.name == ("postgresql" if _pg_mode() else "sqlite"), (
        f"后端选择与配置不一致：CRM_TEST_DATABASE_URL 已设置={_pg_mode()}，实际方言={engine.dialect.name}"
    )
    if _pg_mode():
        assert info["backend"] == "postgresql"
        assert info["server"].startswith("PostgreSQL 16"), info
        assert info["revision"] == HEAD_REVISION
        with engine.connect() as conn:
            version = str(conn.execute(text("select version()")).scalar_one())
            version_num = int(conn.execute(text("select current_setting('server_version_num')")).scalar_one())
        assert version.startswith("PostgreSQL 16")
        assert version_num // 10000 == 16
    else:
        assert info["backend"] == "sqlite"


def test_schema_comes_from_alembic_on_postgres_or_create_all_on_sqlite(env):
    """PG 模式的表由 Alembic 迁移建出（带 alembic_version）；SQLite 回退由 create_all 建出。"""

    engine = env.app.state.engine
    tables = set(inspect(engine).get_table_names())
    assert EXPECTED_TABLES <= tables, tables
    if _pg_mode():
        assert "alembic_version" in tables
        with engine.connect() as conn:
            revision = str(conn.execute(text("select version_num from alembic_version")).scalar_one())
        assert revision == HEAD_REVISION
    else:
        assert "alembic_version" not in tables
        assert tables == EXPECTED_TABLES


def test_acceptance_flows_ac2_to_ac4_persist_on_configured_backend(env):
    """AC2–AC4 的接口路径逐条走 HTTP，并直接查库确认落到了当前配置的后端上。"""

    engine = env.app.state.engine
    client = env.client
    headers = auth_headers()
    expected_dialect = "postgresql" if _pg_mode() else "sqlite"
    assert engine.dialect.name == expected_dialect
    if _pg_mode():
        # 真 PG16 自证：不是 SQLite 模拟，也不是单用户后端。
        with engine.connect() as conn:
            server = str(conn.execute(text("select version()")).scalar_one())
            assert server.startswith("PostgreSQL 16"), server

    # AC4：flex 档位 seat_count=0 可保存；standard 档位 seat_count=0 返回 422 且不落库。
    flex = client.post(
        "/api/crm/memberships",
        json=membership_payload(tier="flex", seat_count=0),
        headers=headers,
    )
    assert flex.status_code == 201, flex.text
    assert flex.json()["seat_count"] == 0
    denied = client.post(
        "/api/crm/memberships",
        json=membership_payload(tier="standard", seat_count=0),
        headers=headers,
    )
    assert denied.status_code == 422, denied.text
    assert denied.json()["code"] == "CRM_MEMBERSHIP_SEAT_COUNT"

    # AC2：expiring（end=today+5）→ suspend → resume 后按当天重新派生出 expiring（不是 active）；
    # 审计表按动作追加 2 条（suspend / resume）。
    near = create_membership(
        env,
        start_date=(TODAY - timedelta(days=100)).isoformat(),
        end_date=(TODAY + timedelta(days=5)).isoformat(),
    )
    assert near["status"] == "expiring"
    mid = near["id"]
    suspended = client.post(
        f"/api/crm/memberships/{mid}/status",
        json={"action": "suspend", "reason": "合同复核"},
        headers=headers,
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["status"] == "suspended"
    resumed = client.post(
        f"/api/crm/memberships/{mid}/status",
        json={"action": "resume"},
        headers=headers,
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "expiring"

    # AC3：expired 会籍 terminate → 409，details 列出允许动作（空）；行仍为 expired、无审计行。
    expired = create_membership(
        env,
        start_date=(TODAY - timedelta(days=60)).isoformat(),
        end_date=(TODAY - timedelta(days=2)).isoformat(),
    )
    assert expired["status"] == "expired"
    conflict = client.post(
        f"/api/crm/memberships/{expired['id']}/status",
        json={"action": "terminate", "reason": "已到期"},
        headers=headers,
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "CRM_MEMBERSHIP_INVALID_ACTION"
    assert conflict.json()["details"] == {"current_status": "expired", "allowed_actions": []}

    # 直接查库：三条合法会籍 + 两条审计都在当前后端里（flex / near / expired；denied 未入库）。
    with env.factory() as session:
        rows = session.scalars(select(Membership)).all()
        assert len(rows) == 3, [row.status.value for row in rows]
        near_row = session.get(Membership, uuid.UUID(mid))
        assert near_row is not None and near_row.status is MembershipStatus.expiring
        expired_row = session.get(Membership, uuid.UUID(expired["id"]))
        assert expired_row is not None and expired_row.status is MembershipStatus.expired
        assert expired_row.terminated_at is None and expired_row.terminate_reason is None
        logs = session.scalars(
            select(MembershipStatusLog).order_by(MembershipStatusLog.created_at, MembershipStatusLog.id)
        ).all()
        assert len(logs) == 2, [(log.action.value, log.from_status.value, log.to_status.value) for log in logs]
        assert [log.action.value for log in logs] == ["suspend", "resume"]
        assert [(log.from_status.value, log.to_status.value) for log in logs] == [
            ("expiring", "suspended"),
            ("suspended", "expiring"),
        ]
        assert all(log.membership_id == uuid.UUID(mid) for log in logs)
