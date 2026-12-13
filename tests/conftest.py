"""测试夹具：临时 SQLite + TestClient + 可注入的「今天」。

测试不依赖 PostgreSQL 即可跑绿；真库校验由 scripts/pg_check.py 单独执行
（真实 PostgreSQL 16，postgres --single 单用户后端）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from crm.db import Base
from crm.models import Company, Contract, ContractStatus, Membership, MembershipStatus, MembershipTier

ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
OTHER_ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")
USER = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001")
SITE = uuid.UUID("cccccccc-0000-4000-8000-000000000001")

COMPANY_A = uuid.UUID("dddddddd-0000-4000-8000-00000000000a")
COMPANY_B = uuid.UUID("dddddddd-0000-4000-8000-00000000000b")
COMPANY_FOREIGN = uuid.UUID("dddddddd-0000-4000-8000-0000000000f0")

CONTRACT_A_DRAFT = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000a1")
CONTRACT_A_ACTIVE = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000a2")
CONTRACT_A_TERMINATED = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000a3")
CONTRACT_B_ACTIVE = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000b1")
CONTRACT_FOREIGN_ACTIVE = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000f1")

# 所有用例共用的「今天」：2026-06-15，便于把边界写成固定日期。
TODAY = date(2026, 6, 15)
ALL_PERMISSIONS = ("crm.membership.read", "crm.membership.write", "crm.membership.status")


def auth_headers(
    *,
    org: uuid.UUID = ORG,
    user: uuid.UUID = USER,
    site: uuid.UUID | None = SITE,
    permissions: tuple[str, ...] = ALL_PERMISSIONS,
) -> dict[str, str]:
    headers = {
        "X-User-Id": str(user),
        "X-Org-Id": str(org),
        "X-Permissions": ",".join(permissions),
    }
    if site is not None:
        headers["X-Site-Id"] = str(site)
    return headers


def _seed(factory) -> None:
    now = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    with factory() as session:
        session.add_all(
            [
                Company(id=COMPANY_A, org_id=ORG, site_id=SITE, name="虚构企业甲", created_at=now, updated_at=now),
                Company(id=COMPANY_B, org_id=ORG, site_id=SITE, name="虚构企业乙", created_at=now, updated_at=now),
                Company(
                    id=COMPANY_FOREIGN,
                    org_id=OTHER_ORG,
                    site_id=None,
                    name="虚构企业外租户",
                    created_at=now,
                    updated_at=now,
                ),
                Contract(
                    id=CONTRACT_A_DRAFT,
                    org_id=ORG,
                    site_id=SITE,
                    company_id=COMPANY_A,
                    contract_no="HT-2026-0001",
                    status=ContractStatus.draft,
                    created_at=now,
                    updated_at=now,
                ),
                Contract(
                    id=CONTRACT_A_ACTIVE,
                    org_id=ORG,
                    site_id=SITE,
                    company_id=COMPANY_A,
                    contract_no="HT-2026-0002",
                    status=ContractStatus.active,
                    created_at=now,
                    updated_at=now,
                ),
                Contract(
                    id=CONTRACT_A_TERMINATED,
                    org_id=ORG,
                    site_id=SITE,
                    company_id=COMPANY_A,
                    contract_no="HT-2026-0003",
                    status=ContractStatus.terminated,
                    created_at=now,
                    updated_at=now,
                ),
                Contract(
                    id=CONTRACT_B_ACTIVE,
                    org_id=ORG,
                    site_id=SITE,
                    company_id=COMPANY_B,
                    contract_no="HT-2026-0004",
                    status=ContractStatus.active,
                    created_at=now,
                    updated_at=now,
                ),
                Contract(
                    id=CONTRACT_FOREIGN_ACTIVE,
                    org_id=OTHER_ORG,
                    site_id=None,
                    company_id=COMPANY_FOREIGN,
                    contract_no="HT-2026-9001",
                    status=ContractStatus.active,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        session.commit()


@dataclass
class Env:
    app: object
    client: TestClient
    factory: object
    holder: dict[str, date]
    today: date = TODAY
    ids: dict[str, uuid.UUID] = field(default_factory=dict)

    def set_today(self, day: date) -> None:
        """把业务「今天」拨到指定日期（接口与批量刷新共用同一 provider）。"""

        self.holder["today"] = day
        self.today = day

    def membership(self, membership_id: uuid.UUID) -> Membership:
        with self.factory() as session:
            row = session.get(Membership, membership_id)
            assert row is not None
            session.expunge(row)
            return row


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    db_url = f"sqlite:///{(tmp_path / 'crm-2816.db').as_posix()}"
    holder: dict[str, date] = {"today": TODAY}
    app = create_app(database_url=db_url, today_provider=lambda: holder["today"])
    Base.metadata.create_all(app.state.engine)
    _seed(app.state.session_factory)
    env = Env(app=app, client=None, factory=app.state.session_factory, holder=holder)
    env.ids = {
        "org": ORG,
        "other_org": OTHER_ORG,
        "user": USER,
        "site": SITE,
        "company_a": COMPANY_A,
        "company_b": COMPANY_B,
        "company_foreign": COMPANY_FOREIGN,
        "contract_a_draft": CONTRACT_A_DRAFT,
        "contract_a_active": CONTRACT_A_ACTIVE,
        "contract_a_terminated": CONTRACT_A_TERMINATED,
        "contract_b_active": CONTRACT_B_ACTIVE,
        "contract_foreign_active": CONTRACT_FOREIGN_ACTIVE,
    }
    with TestClient(app) as client:
        env.client = client
        yield env
    if app.state.engine is not None:
        app.state.engine.dispose()


@pytest.fixture()
def api(env: Env) -> TestClient:
    return env.client


@pytest.fixture()
def headers() -> dict[str, str]:
    return auth_headers()


def membership_payload(**overrides) -> dict:
    """默认：甲乙企业、standard、2 席位、一年期，覆盖 2026 全年。"""

    payload = {
        "company_id": str(COMPANY_A),
        "contract_id": None,
        "tier": "standard",
        "seat_count": 2,
        "annual_fee_fen": 12_000_00,
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
    }
    payload.update(overrides)
    return payload


def create_membership(env: Env, headers: dict[str, str] | None = None, **overrides) -> dict:
    response = env.client.post(
        "/api/crm/memberships",
        json=membership_payload(**overrides),
        headers=headers or auth_headers(),
    )
    assert response.status_code == 201, response.text
    return response.json()


def seed_membership(env: Env, status: MembershipStatus, **overrides) -> uuid.UUID:
    """直接落一条指定状态的会籍，用于人工操作的状态准入测试。"""

    now = datetime(2026, 5, 1, 8, 0, tzinfo=timezone.utc)
    defaults = {
        "company_id": COMPANY_A,
        "contract_id": None,
        "tier": MembershipTier.standard,
        "seat_count": 2,
        "annual_fee_fen": 50_000,
        "start_date": date(2026, 1, 1),
        "end_date": date(2026, 12, 31),
        "status": status,
        "created_at": now,
        "updated_at": now,
        "status_changed_at": now,
    }
    defaults.update(overrides)
    with env.factory() as session:
        row = Membership(
            id=uuid.uuid4(),
            org_id=ORG,
            site_id=SITE,
            **defaults,
        )
        session.add(row)
        session.commit()
        return row.id
