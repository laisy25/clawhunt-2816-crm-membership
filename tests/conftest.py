"""测试夹具：默认临时 SQLite；设置 CRM_TEST_DATABASE_URL 时切到真实 PostgreSQL 16。

后端只由环境变量切换，用例本身不感知：

- **未设置 `CRM_TEST_DATABASE_URL`**：回退 SQLite——每个用例一个临时文件库，
  `Base.metadata.create_all` 建表，不需要 Docker / PostgreSQL / Redis。
- **设置了 `CRM_TEST_DATABASE_URL=postgresql+psycopg://...`**（`postgresql://` 也接受，
  自动补 `+psycopg` 驱动）：整个 pytest 会话跑在真实 PostgreSQL 16 上——
  1. 会话启动时先执行一次 Alembic `upgrade head`（与生产同一条迁移路径），
     并校验 `alembic_version == 2816a1_memberships`、`server_version_num` 属 PG 16；
  2. 每个用例开始前 `TRUNCATE` 4 张业务表再播种，用例之间互不影响。
  ⚠️ 该库里的 4 张业务表会被清空，请指向**专用测试库**。

注意：`CRM_DATABASE_URL`（生产 / 本地起服务用）不会被测试当作测试库；若它指向
PostgreSQL 而 `CRM_TEST_DATABASE_URL` 未设置，会话头会打印告警，避免误以为跑在 PG 上。

实际后端会写进 pytest 头部与终端摘要（`crm-test-backend: ...`），原始日志即可自证。
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.main import create_app
from crm.db import Base
from crm.models import Company, Contract, ContractStatus, Membership, MembershipStatus, MembershipTier

ROOT = Path(__file__).resolve().parents[1]

# 测试后端：设置它就切到真实 PostgreSQL 16；不设置则回退 SQLite。
PG_URL_ENV = "CRM_TEST_DATABASE_URL"
HEAD_REVISION = "2816a1_memberships"
BUSINESS_TABLES = ("crm_membership_status_logs", "crm_memberships", "contracts", "companies")
# 连不上测试库时快速失败：libpq 默认不设超时时，本机连被拒端口要等 ~130s 才报错。
PG_CONNECT_TIMEOUT = 5

# 会话级后端信息：pytest 头部、终端摘要与 tests/test_backend.py 共用。
_BACKEND: dict[str, str] = {}
_PREPARED = False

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


# ---------------------------------------------------------------------------
# 后端选择：SQLite 回退 或 真实 PostgreSQL 16
# ---------------------------------------------------------------------------


def _mask_url(url: str) -> str:
    """日志里只留 user/host/port/db，不打印密码。"""

    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # pragma: no cover - 防御性分支
        return "<unparsable-url>"


def _normalize_pg_url(url: str) -> str:
    """接受 postgresql:// 与 postgres:// 写法，统一到已安装的 psycopg3 驱动。"""

    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def pg_test_url() -> str | None:
    """读取测试专用的 PG 连接串；未设置返回 None（走 SQLite 回退）。"""

    raw = (os.environ.get(PG_URL_ENV) or "").strip()
    if not raw:
        return None
    return _normalize_pg_url(raw)


def _precheck_pg(url: str) -> None:
    """先用短超时探一次库：连不上/认证失败时立即报错，不让 Alembic 卡在 libpq 默认超时里。"""

    engine = create_engine(url, connect_args={"connect_timeout": PG_CONNECT_TIMEOUT}, pool_pre_ping=False)
    try:
        with engine.connect():
            pass
    except Exception as exc:  # noqa: BLE001 - 统一转成可读的 UsageError
        raise pytest.UsageError(
            f"连不上 PostgreSQL 测试库（{_mask_url(url)}，{PG_CONNECT_TIMEOUT}s 超时）：{exc}"
        ) from exc
    finally:
        engine.dispose()


def _run_alembic_upgrade(url: str) -> None:
    """对测试库执行 Alembic upgrade head（与生产同一条迁移路径）。"""

    env = {**os.environ, "CRM_DATABASE_URL": url, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if proc.returncode != 0:
        raise pytest.UsageError(
            f"测试库执行 Alembic 迁移失败（alembic upgrade head，exit {proc.returncode}）。"
            f"请确认 {PG_URL_ENV} 可连接（专用测试库，空库或已迁移库均可）。\n"
            f"--- stdout ---\n{(proc.stdout or '')[-2000:]}\n--- stderr ---\n{(proc.stderr or '')[-2000:]}"
        )


def _inspect_pg(url: str) -> dict[str, str]:
    """连库核对：真实 PostgreSQL 16 + 迁移到 head；返回可打印的后端信息。"""

    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": PG_CONNECT_TIMEOUT})
    try:
        with engine.connect() as conn:
            server = str(conn.execute(text("select version()")).scalar_one())
            revision = str(conn.execute(text("select version_num from alembic_version")).scalar_one())
            database = str(conn.execute(text("select current_database()")).scalar_one())
            server_version_num = int(conn.execute(text("select current_setting('server_version_num')")).scalar_one())
    finally:
        engine.dispose()

    server_short = server.split(",")[0].strip()
    if server_version_num // 10000 != 16:
        raise pytest.UsageError(
            f"{PG_URL_ENV} 期望 PostgreSQL 16，实际是 {server_short}（server_version_num={server_version_num}）"
        )
    if revision != HEAD_REVISION:
        raise pytest.UsageError(
            f"测试库迁移版本 {revision} != 期望 {HEAD_REVISION}；请检查 Alembic 迁移是否完整"
        )
    parsed = make_url(url)
    target = f"{parsed.host or 'localhost'}:{parsed.port or 5432}/{database}"
    return {
        "backend": "postgresql",
        "server": server_short,
        "target": target,
        "revision": revision,
        "summary": f"PostgreSQL 16 真服务器（{server_short}）@ {target} | alembic upgrade head -> {revision}",
    }


def _prepare_backend() -> None:
    """幂等：会话第一次用到时确定后端；PG 模式先迁移再核对版本。"""

    global _PREPARED
    if _PREPARED:
        return
    url = pg_test_url()
    if url is None:
        _BACKEND.clear()
        _BACKEND["backend"] = "sqlite"
        _BACKEND["summary"] = "sqlite 回退（未设置 CRM_TEST_DATABASE_URL；每用例独立临时库）"
        _PREPARED = True
        return
    if url.startswith("sqlite"):
        raise pytest.UsageError(
            f"{PG_URL_ENV} 指向 SQLite；要回退 SQLite 请直接不设置该变量（不要把它设成 sqlite://...）"
        )
    _precheck_pg(url)
    _run_alembic_upgrade(url)
    _BACKEND.clear()
    _BACKEND.update(_inspect_pg(url))
    _PREPARED = True


def active_backend() -> dict[str, str]:
    """当前测试后端信息（供 pytest 钩子与 tests/test_backend.py 断言）。"""

    _prepare_backend()
    return dict(_BACKEND)


def pytest_sessionstart(session) -> None:  # noqa: ARG001 - pytest hook signature
    """会话开始即迁移测试库；失败时以 USAGE_ERROR 退出（不跑半套用例）。"""

    _prepare_backend()


def pytest_report_header(config) -> list[str]:  # noqa: ARG001 - pytest hook signature
    info = active_backend()
    lines = [f"crm-test-backend: {info['summary']}"]
    prod_url = (os.environ.get("CRM_DATABASE_URL") or "").strip()
    if info["backend"] == "sqlite" and prod_url and not prod_url.startswith("sqlite"):
        lines.append(
            "crm-test-warning: 检测到 CRM_DATABASE_URL 指向非 SQLite（"
            f"{_mask_url(prod_url)}），但未设置 {PG_URL_ENV}；本次测试仍走 SQLite 回退，"
            "要跑 PG16 请设置 CRM_TEST_DATABASE_URL"
        )
    return lines


def pytest_terminal_summary(terminalreporter) -> None:
    """即使 -q 收起了头部，也在结尾补一行后端自证。"""

    if not _PREPARED:
        return
    info = _BACKEND
    if info.get("backend") == "postgresql":
        terminalreporter.write_line(
            f"crm-test-backend: PostgreSQL 16 真服务器 @ {info['target']} | alembic {info['revision']}"
        )
    else:
        terminalreporter.write_line("crm-test-backend: sqlite 回退（未设置 CRM_TEST_DATABASE_URL）")


def _reset_pg_tables(engine) -> None:
    """每个用例前的隔离：TRUNCATE 4 张业务表（PG 模式专用）。"""

    table_list = ", ".join(BUSINESS_TABLES)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {table_list} RESTART IDENTITY CASCADE"))


# ---------------------------------------------------------------------------
# 种子数据与工具函数
# ---------------------------------------------------------------------------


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
    """每个用例一个干净库：PG16 → TRUNCATE 后播种；SQLite → 临时文件 + create_all。"""

    info = active_backend()
    holder: dict[str, date] = {"today": TODAY}
    if info["backend"] == "postgresql":
        db_url = pg_test_url()
        assert db_url is not None, "PG 模式缺少 CRM_TEST_DATABASE_URL"
        app = create_app(database_url=db_url, today_provider=lambda: holder["today"])
        _reset_pg_tables(app.state.engine)
    else:
        db_url = f"sqlite:///{(tmp_path / 'crm-2816.db').as_posix()}"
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
