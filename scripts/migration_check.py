"""真实 PostgreSQL 16 上的 Alembic 三步迁移校验（S2-CRM-019）。

三步是发布评审的固定动作，脚本逐步记录退出码，任何一步非 0 就整体失败：

    upgrade head     建表（4 张业务表 + alembic_version）
    downgrade base   回滚到空库（证明 downgrade 可执行、不是只写不跑）
    upgrade head     再次升级（证明迁移可重复执行）

顺带在真库上验四件事：
- 4 张表与 2 个多租户组合索引存在；
- CHECK 约束真的在库里（start_date <= end_date、年费非负、tier/status 取值）；
- 三类非法行被 PostgreSQL 拒绝（不是只靠应用层）；
- alembic_version 记录的 revision 与迁移文件一致。

用法：
    python scripts/migration_check.py                # 结果写 evidence/migration.txt
    python scripts/migration_check.py --keep         # 保留 var/pgdata-mig 便于排查
    CRM_PG_BIN=/path/to/pgsql/bin python scripts/migration_check.py

不依赖 Docker；需要本机有 PostgreSQL 16 的 bin 目录（含 initdb/pg_ctl/psql）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "migration.txt"
DATADIR = ROOT / "var" / "pgdata-mig"
LOGFILE = ROOT / "var" / "pg-mig.log"
DB_NAME = "member_space_2816"
REVISION = "2816a1_memberships"
EXPECTED_TABLES = ["companies", "contracts", "crm_membership_status_logs", "crm_memberships"]

LINES: list[str] = []


def say(text: str = "") -> None:
    print(text)
    LINES.append(text)


def pg_bin() -> Path:
    candidates = []
    if os.environ.get("CRM_PG_BIN"):
        candidates.append(Path(os.environ["CRM_PG_BIN"]))
    candidates += [
        Path(r"C:\pg16\pgsql\bin"),
        ROOT.parents[1] / "_pg" / "ext" / "pgsql" / "bin",
    ]
    for candidate in candidates:
        exe = candidate / ("psql.exe" if os.name == "nt" else "psql")
        if exe.exists():
            return candidate
    raise SystemExit("找不到 PostgreSQL 16 的 bin 目录，请用 CRM_PG_BIN 指定")


def run(cmd: list[str], *, env: dict[str, str] | None = None, stdin: str | None = None) -> tuple[int, str, str]:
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


def start_server(bin_dir: Path, port: int) -> None:
    if DATADIR.exists():
        shutil.rmtree(DATADIR)
    DATADIR.parent.mkdir(parents=True, exist_ok=True)
    for name, args in (
        ("initdb", ["-D", str(DATADIR), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C"]),
    ):
        exe = bin_dir / (f"{name}.exe" if os.name == "nt" else name)
        result = subprocess.run([str(exe), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        say(f"[{name}] exit={result.returncode}")
        if result.returncode != 0:
            raise SystemExit(f"initdb 失败：{result.stdout}\n{result.stderr}")

    # pg_ctl 会派生 postgres 进程并让它继承句柄：这里不能用管道接输出，
    # 否则父进程永远等不到 EOF（会假死）。服务端日志交给 -l，pg_ctl 自身输出丢弃。
    pg_ctl = bin_dir / ("pg_ctl.exe" if os.name == "nt" else "pg_ctl")
    start = subprocess.run(
        [str(pg_ctl), "-D", str(DATADIR), "-l", str(LOGFILE), "-o", f"-p {port} -h 127.0.0.1", "-w", "start"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    say(f"[pg_ctl start] exit={start.returncode}")
    if start.returncode != 0:
        detail = LOGFILE.read_text(encoding="utf-8", errors="replace") if LOGFILE.exists() else ""
        raise SystemExit(f"pg_ctl start 失败（{LOGFILE}）：\n{detail[-800:]}")

    isready = bin_dir / ("pg_isready.exe" if os.name == "nt" else "pg_isready")
    for _ in range(40):
        code, out, _err = run([str(isready), "-h", "127.0.0.1", "-p", str(port), "-U", "postgres"])
        if code == 0:
            say(f"[ready] {out.strip()}")
            return
        time.sleep(0.5)
    raise SystemExit("PostgreSQL 未在 20 秒内就绪")


def psql(bin_dir: Path, port: int, sql: str, *, database: str = DB_NAME) -> tuple[int, str, str]:
    exe = bin_dir / ("psql.exe" if os.name == "nt" else "psql")
    return run(
        [
            str(exe),
            "-h",
            "127.0.0.1",
            "-p",
            str(port),
            "-U",
            "postgres",
            "-d",
            database,
            "-v",
            "ON_ERROR_STOP=1",
            "-tAc",
            sql,
        ]
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=55432)
    parser.add_argument("--keep", action="store_true", help="保留 var/pgdata-mig")
    args = parser.parse_args()

    bin_dir = pg_bin()
    say("== 环境 ==")
    code, out, _err = run([str(bin_dir / ("postgres.exe" if os.name == "nt" else "postgres")), "--version"])
    say(f"$ postgres --version -> {out.strip()} (exit={code})")
    say(f"bin: {bin_dir}")
    say(f"port: {args.port}")
    say()

    start_server(bin_dir, args.port)
    createdb = bin_dir / ("createdb.exe" if os.name == "nt" else "createdb")
    create = subprocess.run(
        [str(createdb), "-h", "127.0.0.1", "-p", str(args.port), "-U", "postgres", DB_NAME],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    say(f"[createdb {DB_NAME}] exit={create.returncode} {create.stderr.strip()}")
    say()

    url = f"postgresql+psycopg://postgres@127.0.0.1:{args.port}/{DB_NAME}"
    env = {"CRM_DATABASE_URL": url, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    steps = [
        ("三步 1/3  alembic upgrade head", ["upgrade", "head"]),
        ("三步 2/3  alembic downgrade base", ["downgrade", "base"]),
        ("三步 3/3  alembic upgrade head", ["upgrade", "head"]),
    ]
    codes: list[int] = []
    for label, argv in steps:
        code, out, err = run([sys.executable, "-m", "alembic", *argv], env=env)
        codes.append(code)
        say(f"== {label} ==")
        say(f"$ CRM_DATABASE_URL={url} python -m alembic {' '.join(argv)}")
        say(f"exit code: {code}")
        for line in (out + err).strip().splitlines()[-4:]:
            say(f"  {line}")
        say()

    say("== 迁移后 schema（public）==")
    code, out, err = psql(
        bin_dir,
        args.port,
        "select table_name from information_schema.tables where table_schema='public' order by 1;",
    )
    tables = [line for line in out.splitlines() if line.strip()]
    say(f"tables: {', '.join(tables)}")
    missing = [name for name in EXPECTED_TABLES if name not in tables]
    say(f"业务表齐全: {'是' if not missing else '否 ' + ','.join(missing)}")

    code, out, _err = psql(
        bin_dir,
        args.port,
        "select count(*) from pg_indexes where schemaname='public' "
        "and indexname in ('ix_crm_memberships_org_status','ix_crm_memberships_org_end_date');",
    )
    say(f"多租户组合索引数: {out.strip()}（期望 2）")

    code, out, _err = psql(
        bin_dir,
        args.port,
        "select conname from pg_constraint where conrelid='crm_memberships'::regclass "
        "and contype='c' order by 1;",
    )
    checks = [line for line in out.splitlines() if line.strip()]
    say(f"crm_memberships CHECK 约束: {', '.join(checks)}")

    code, out, _err = psql(bin_dir, args.port, "select version_num from alembic_version;")
    say(f"alembic_version: {out.strip()}（期望 {REVISION}）")
    say()

    say("== 库层约束实测（期望全部被拒绝）==")
    invalid = [
        (
            "start_date > end_date",
            "insert into companies(id,name,org_id,created_at,updated_at) values"
            " ('11111111-1111-4111-8111-111111111111','x','22222222-2222-4222-8222-222222222222',now(),now());"
            "insert into crm_memberships(id,company_id,tier,seat_count,annual_fee_fen,start_date,end_date,status,"
            "org_id,created_at,updated_at) values"
            " ('33333333-3333-4333-8333-333333333333','11111111-1111-4111-8111-111111111111','standard',1,100,"
            "'2026-12-31','2026-01-01','active','22222222-2222-4222-8222-222222222222',now(),now());",
        ),
        (
            "annual_fee_fen < 0",
            "insert into crm_memberships(id,company_id,tier,seat_count,annual_fee_fen,start_date,end_date,status,"
            "org_id,created_at,updated_at) values"
            " ('44444444-4444-4444-8444-444444444444','11111111-1111-4111-8111-111111111111','standard',1,-1,"
            "'2026-01-01','2026-12-31','active','22222222-2222-4222-8222-222222222222',now(),now());",
        ),
        (
            "tier 非法",
            "insert into crm_memberships(id,company_id,tier,seat_count,annual_fee_fen,start_date,end_date,status,"
            "org_id,created_at,updated_at) values"
            " ('55555555-5555-4555-8555-555555555555','11111111-1111-4111-8111-111111111111','gold',1,100,"
            "'2026-01-01','2026-12-31','active','22222222-2222-4222-8222-222222222222',now(),now());",
        ),
        (
            "status 非法",
            "insert into crm_memberships(id,company_id,tier,seat_count,annual_fee_fen,start_date,end_date,status,"
            "org_id,created_at,updated_at) values"
            " ('66666666-6666-4666-8666-666666666666','11111111-1111-4111-8111-111111111111','standard',1,100,"
            "'2026-01-01','2026-12-31','frozen','22222222-2222-4222-8222-222222222222',now(),now());",
        ),
    ]
    rejected = 0
    for label, sql in invalid:
        code, out, err = psql(bin_dir, args.port, sql)
        text = (out + err).strip().splitlines()
        reason = next((line.strip() for line in text if "violates" in line), (text[-1] if text else ""))
        ok = code != 0
        rejected += int(ok)
        say(f"- {label}: exit={code} {'已拒绝' if ok else '未被拒绝!'} :: {reason[:160]}")
    say()

    # 清理演示数据，让后续手工测试从空库开始。
    psql(
        bin_dir,
        args.port,
        "delete from crm_memberships; delete from contracts; delete from companies;",
    )

    pg_ctl = bin_dir / ("pg_ctl.exe" if os.name == "nt" else "pg_ctl")
    stop = subprocess.run(
        [str(pg_ctl), "-D", str(DATADIR), "-m", "fast", "-w", "stop"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    say(f"[pg_ctl stop] exit={stop.returncode}")
    if not args.keep and DATADIR.exists():
        shutil.rmtree(DATADIR, ignore_errors=True)

    say()
    say(f"结论: 迁移三步 rc={codes}，非法行拒绝 {rejected}/{len(invalid)}，业务表齐全={'是' if not missing else '否'}")
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    return 0 if all(code == 0 for code in codes) and not missing and rejected == len(invalid) else 1


if __name__ == "__main__":
    raise SystemExit(main())
