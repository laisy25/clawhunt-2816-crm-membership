"""在真实 PostgreSQL 16 上验证本单 DDL 与状态派生口径。

本脚本**不占端口**：用单用户后端 ``postgres --single -D <datadir> postgres`` 跑真实的
planner / executor / 约束检查，只是没有网络与并发；DDL 由 Alembic 离线 SQL 生成，
与实际发布路径一致。需要「真服务器 + 真 Alembic 三步迁移」时用
``scripts/migration_check.py``（起临时集群、upgrade/downgrade/upgrade 逐步记录退出码）。

流程：
1. initdb 建临时实例（var/pgdata-2816，已存在则重建）；
2. ``alembic upgrade head --sql`` 生成 PG 方言 DDL，逐条灌进单用户后端；
3. 用 SQL 复现 derive_membership_status 的判定顺序，与 Python 结果逐行比对；
4. 故意写入非法行，验证 CHECK 约束在库层生效；
5. 跑一次「日终批量刷新」UPDATE，核对人工状态不被覆盖、其余按日期重算；
6. 结果写 evidence/postgres-check.txt，失败退出码 1。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crm.domain.status import derive_status_from_dates  # noqa: E402

EVIDENCE = ROOT / "evidence" / "postgres-check.txt"
DATADIR = ROOT / "var" / "pgdata-2816"
TODAY = date(2026, 6, 15)
WINDOW = 30
PG_VERSION = "16"


def pg_bin() -> Path:
    candidates = []
    if os.environ.get("CRM_PG_BIN"):
        candidates.append(Path(os.environ["CRM_PG_BIN"]))
    candidates.append(ROOT.parents[1] / "_pg" / "ext" / "pgsql" / "bin")
    for candidate in candidates:
        exe = candidate / ("postgres.exe" if os.name == "nt" else "postgres")
        if exe.exists():
            return candidate
    raise SystemExit("找不到 PostgreSQL 16 的 bin 目录，请用 CRM_PG_BIN 指定")


def run(cmd: list[str], *, stdin: str | None = None, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    result = subprocess.run(
        cmd,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **(env or {})},
    )
    return result.returncode, result.stdout or "", result.stderr or ""


def initdb(bin_dir: Path) -> str:
    if DATADIR.exists():
        shutil.rmtree(DATADIR)
    DATADIR.parent.mkdir(parents=True, exist_ok=True)
    code, out, err = run(
        [
            str(bin_dir / ("initdb.exe" if os.name == "nt" else "initdb")),
            "-D",
            str(DATADIR),
            "-U",
            "postgres",
            "-A",
            "trust",
            "-E",
            "UTF8",
            "--locale=C",
        ]
    )
    if not (DATADIR / "PG_VERSION").exists():
        raise SystemExit(f"initdb 失败：\n{out}\n{err}")
    return "initdb -U postgres -A trust -E UTF8 --locale=C 完成"


def alembic_sql() -> str:
    """生成真实的 Alembic 迁移 SQL（PG 方言，离线模式不连库）。

    只取 stdout：alembic 的 INFO 日志走 stderr，混进来会被当成 SQL 语句。
    """

    code, out, err = run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head", "--sql"],
        env={
            "CRM_DATABASE_URL": "postgresql+psycopg://postgres@127.0.0.1:15816/crm2816",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        },
    )
    if code != 0 or "CREATE TABLE crm_memberships" not in out:
        raise SystemExit(f"alembic 离线 SQL 生成失败（exit {code}）：\n{out[:1500]}\n{err[:1500]}")
    return out


def statements(sql: str) -> list[str]:
    """把迁移 SQL 拆成单行语句：单用户后端按行执行。"""

    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    joined = " ".join(lines)
    chunks = [re.sub(r"\s+", " ", chunk).strip() for chunk in joined.split(";")]
    skip = {"", "BEGIN", "COMMIT"}
    return [chunk + ";" for chunk in chunks if chunk.upper() not in skip]


def single(bin_dir: Path, batch: list[str]) -> str:
    exe = bin_dir / ("postgres.exe" if os.name == "nt" else "postgres")
    _, out, err = run([str(exe), "--single", "-D", str(DATADIR), "postgres"], stdin="\n".join(batch) + "\n")
    return out + err


def parse_rows(raw: str) -> list[dict[str, str]]:
    """解析单用户后端的展开式输出：每行一条 ``n: col = "value"``，``----`` 收尾。"""

    rows: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in raw.splitlines():
        if re.fullmatch(r"\s*-+\s*", line):
            if current:
                rows.append(current)
                current = {}
            continue
        match = re.search(r"\d+:\s+(\w+) = \"(.*?)\"", line)
        if match:
            current[match.group(1)] = match.group(2)
    if current:
        rows.append(current)
    return rows


def case_matrix() -> list[tuple[str, date, date, date]]:
    """覆盖 start 当天、end 当天、end 前第 30/31 天、过期次日、闰年与 60 个月边界。"""

    return [
        ("pending_before_start", TODAY, date(2026, 7, 1), date(2027, 6, 30)),
        ("start_day_active", TODAY, TODAY, date(2027, 6, 14)),
        ("active_mid_term", TODAY, date(2026, 1, 1), date(2026, 12, 31)),
        ("expiring_31_days", TODAY, date(2026, 1, 1), date(2026, 7, 16)),
        ("expiring_30_days", TODAY, date(2026, 1, 1), date(2026, 7, 15)),
        ("expiring_end_day", TODAY, date(2026, 1, 1), TODAY),
        ("expired_day_after_end", TODAY, date(2026, 1, 1), date(2026, 6, 14)),
        ("expired_far_back", TODAY, date(2025, 1, 1), date(2025, 12, 31)),
        ("leap_start_active", TODAY, date(2024, 2, 29), date(2029, 2, 28)),
        ("sixty_months_max", TODAY, date(2026, 1, 31), date(2031, 1, 30)),
    ]


def sql_literal(day: date) -> str:
    return f"DATE '{day.isoformat()}'"


DERIVE_CASE = (
    "CASE WHEN {today} < start_date THEN 'pending'"
    " WHEN {today} > end_date THEN 'expired'"
    f" WHEN end_date - {{today}} <= {WINDOW} THEN 'expiring'"
    " ELSE 'active' END"
)


def derive_probe_sql(matrix: list[tuple[str, date, date, date]]) -> list[str]:
    out = [
        "CREATE TABLE derive_probe (id integer PRIMARY KEY, label text NOT NULL, today date NOT NULL,"
        " start_date date NOT NULL, end_date date NOT NULL, expected text NOT NULL);",
    ]
    for index, (label, today, start, end) in enumerate(matrix, start=1):
        expected = derive_status_from_dates(start, end, today, WINDOW).value
        out.append(
            "INSERT INTO derive_probe (id, label, today, start_date, end_date, expected) VALUES"
            f" ({index}, '{label}', {sql_literal(today)}, {sql_literal(start)}, {sql_literal(end)}, '{expected}');"
        )
    # 每行都带上 SQL 派生值、Python 期望值和对错标记，便于从输出直接肉眼复核。
    out.append(
        "SELECT p.id, p.label, p.expected AS py_expected,"
        f" {DERIVE_CASE.format(today='p.today')} AS sql_derived,"
        f" CASE WHEN p.expected = {DERIVE_CASE.format(today='p.today')} THEN 'MATCH' ELSE 'MISMATCH' END AS verdict"
        " FROM derive_probe p ORDER BY p.id;"
    )
    return out


def constraint_probes() -> list[str]:
    base = (
        "INSERT INTO crm_memberships (id, org_id, company_id, tier, seat_count, annual_fee_fen,"
        " start_date, end_date, status, created_at, updated_at)"
    )
    stamp = "'2026-06-01T00:00:00Z'"
    company = "'11111111-1111-4111-8111-111111111111'"
    org = "'99999999-9999-4999-8999-999999999999'"
    return [
        "INSERT INTO companies (id, org_id, name, created_at, updated_at) VALUES"
        f" ({company}, {org}, '虚构企业甲', {stamp}, {stamp});",
        # 合法行：证明表结构可用
        base + f" VALUES ('22222222-2222-4222-8222-222222222222', {org}, {company}, 'standard', 2, 120000,"
        f" DATE '2026-01-01', DATE '2026-12-31', 'active', {stamp}, {stamp});",
        # 以下四行应被 PostgreSQL 拒绝
        base + f" VALUES ('33333333-3333-4333-8333-333333333333', {org}, {company}, 'standard', 2, 120000,"
        f" DATE '2026-12-31', DATE '2026-01-01', 'active', {stamp}, {stamp});",
        base + f" VALUES ('44444444-4444-4444-8444-444444444444', {org}, {company}, 'standard', 2, -1,"
        f" DATE '2026-01-01', DATE '2026-12-31', 'active', {stamp}, {stamp});",
        base + f" VALUES ('55555555-5555-4555-8555-555555555555', {org}, {company}, 'gold', 2, 120000,"
        f" DATE '2026-01-01', DATE '2026-12-31', 'active', {stamp}, {stamp});",
        base + f" VALUES ('66666666-6666-4666-8666-666666666666', {org}, {company}, 'standard', 2, 120000,"
        f" DATE '2026-01-01', DATE '2026-12-31', 'frozen', {stamp}, {stamp});",
        "SELECT 'CONSTRAINT_PROBES_SENT';",
    ]


BATCH_IDS = [
    "77777777-7777-4777-8777-777777777777",
    "88888888-8888-4888-8888-888888888888",
    "99999999-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "99999999-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "99999999-cccc-4ccc-8ccc-cccccccccccc",
]


def batch_refresh_sql() -> list[str]:
    """日终批量刷新（另一单）的 SQL 口径：人工状态不动，其余按日期重算。"""

    stamp = "'2026-06-01T00:00:00Z'"
    company = "'11111111-1111-4111-8111-111111111111'"
    org = "'99999999-9999-4999-8999-999999999999'"
    rows = [
        (BATCH_IDS[0], "active", "2026-01-01", "2026-12-31"),
        (BATCH_IDS[1], "active", "2026-01-01", "2026-07-10"),
        (BATCH_IDS[2], "active", "2025-01-01", "2025-12-31"),
        (BATCH_IDS[3], "suspended", "2025-01-01", "2025-12-31"),
        (BATCH_IDS[4], "pending", "2026-09-01", "2027-08-31"),
    ]
    out = []
    for row_id, status, start, end in rows:
        out.append(
            "INSERT INTO crm_memberships (id, org_id, company_id, tier, seat_count, annual_fee_fen,"
            " start_date, end_date, status, created_at, updated_at) VALUES"
            f" ('{row_id}', {org}, {company}, 'standard', 2, 120000, DATE '{start}', DATE '{end}',"
            f" '{status}', {stamp}, {stamp});"
        )
    out.append(
        "UPDATE crm_memberships SET status = CASE WHEN status IN ('terminated','suspended') THEN status"
        f" WHEN DATE '2026-06-15' < start_date THEN 'pending'"
        f" WHEN DATE '2026-06-15' > end_date THEN 'expired'"
        f" WHEN end_date - DATE '2026-06-15' <= {WINDOW} THEN 'expiring'"
        " ELSE 'active' END WHERE tier = 'standard' AND org_id = "
        f"{org} AND deleted_at IS NULL;"
    )
    out.append(
        "SELECT id, status FROM crm_memberships WHERE id IN ("
        + ", ".join(f"'{item}'" for item in BATCH_IDS)
        + ") ORDER BY id;"
    )
    return out


EXPECTED_CONSTRAINTS = {
    "date_range": "ck_crm_memberships_date_range",
    "fee": "ck_crm_memberships_fee_non_negative",
    "tier": "membership_tier",
    "status": "membership_status",
}


def main() -> int:
    bin_dir = pg_bin()
    code, version, _ = run([str(bin_dir / ("postgres.exe" if os.name == "nt" else "postgres")), "--version"])
    version = version.strip()
    if PG_VERSION not in version:
        raise SystemExit(f"期望 PostgreSQL {PG_VERSION}，实际：{version}")

    initdb_summary = initdb(bin_dir)
    migration_sql = alembic_sql()
    ddl_statements = statements(migration_sql)

    matrix = case_matrix()
    batch = [
        *ddl_statements,
        *derive_probe_sql(matrix),
        *constraint_probes(),
        *batch_refresh_sql(),
    ]
    raw = single(bin_dir, batch)
    rows = parse_rows(raw)

    problems: list[str] = []

    # 1) Alembic DDL：四张业务表 + 版本表都建出来，且没有非约束类报错
    for table in ("companies", "contracts", "crm_memberships", "crm_membership_status_logs", "alembic_version"):
        if f"CREATE TABLE {table}" not in migration_sql:
            problems.append(f"迁移 SQL 缺少 CREATE TABLE {table}")
    ddl_errors = [
        line
        for line in raw.splitlines()
        if "ERROR" in line and "violates check constraint" not in line and "CONSTRAINT_PROBES" not in line
    ]
    if ddl_errors:
        problems.append("DDL 执行报错：" + " | ".join(ddl_errors[:3]))

    # 2) 派生比对：probe 行特征是有 label + verdict
    probe_rows = [row for row in rows if "verdict" in row]
    matched = [row for row in probe_rows if row["verdict"] == "MATCH"]
    if len(matched) < len(matrix):
        problems.append(f"派生比对未全过：MATCH {len(matched)} / 期望 {len(matrix)}")

    # 3) 约束：四条非法行各自撞到对应 CHECK
    constraint_hits = re.findall(r"violates check constraint \"([^\"]+)\"", raw)
    for label, name in EXPECTED_CONSTRAINTS.items():
        if name not in constraint_hits:
            problems.append(f"CHECK 约束未生效：{name}（{label}）")

    # 4) 批量刷新：与纯函数逐行一致，suspended 保持不变
    status_by_id = {row["id"]: row["status"] for row in rows if row.get("id") in BATCH_IDS}
    expected_batch = {
        BATCH_IDS[0]: derive_status_from_dates(date(2026, 1, 1), date(2026, 12, 31), TODAY, WINDOW).value,
        BATCH_IDS[1]: derive_status_from_dates(date(2026, 1, 1), date(2026, 7, 10), TODAY, WINDOW).value,
        BATCH_IDS[2]: derive_status_from_dates(date(2025, 1, 1), date(2025, 12, 31), TODAY, WINDOW).value,
        BATCH_IDS[3]: "suspended",
        BATCH_IDS[4]: derive_status_from_dates(date(2026, 9, 1), date(2027, 8, 31), TODAY, WINDOW).value,
    }
    if status_by_id != expected_batch:
        problems.append(f"批量刷新结果不一致：{status_by_id} != {expected_batch}")

    lines = [
        version,
        f"initdb: {initdb_summary}",
        "运行方式: postgres --single -D var/pgdata-2816 postgres（不占端口，跑真实 executor/约束；TCP 三步迁移见 scripts/migration_check.py）",
        f"迁移 SQL: alembic upgrade head --sql（{len(ddl_statements)} 条语句，PG 方言）",
        "",
        "== 派生口径比对（SQL CASE vs Python derive_status_from_dates，N=30，today=2026-06-15）==",
        "id | label | py_expected | sql_derived | verdict",
        *[
            f"{row['id']} | {row['label']} | {row['py_expected']} | {row['sql_derived']} | {row['verdict']}"
            for row in probe_rows
        ],
        "",
        "== 库层约束（非法行被 PostgreSQL 拒绝）==",
        *[line.split("ERROR:")[-1].strip() for line in raw.splitlines() if "violates check constraint" in line],
        "",
        "== 日终批量刷新 UPDATE 后状态 ==",
        *[f"{row_id[-4:]} -> {status}" for row_id, status in status_by_id.items()],
        "",
        "结论: " + ("全部通过" if not problems else "存在问题 -> " + "；".join(problems)),
    ]
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
