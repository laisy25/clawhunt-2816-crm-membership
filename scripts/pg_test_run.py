"""在本机真实 PostgreSQL 16 上跑**全量** pytest，并把原始日志写进 evidence/tests.txt。

与 `scripts/run_tests.py` 的区别：本脚本先起一个临时 PostgreSQL 16 集群（独立端口，
跑完即停，不碰系统已有实例），建专用测试库，再设置 `CRM_TEST_DATABASE_URL` 调
`scripts/run_tests.py`。于是：

1. `tests/conftest.py` 在 pytest 会话启动时对测试库执行 Alembic `upgrade head`；
2. 全部用例（AC1–AC4 的单元测试、接口测试、鲁棒性矩阵、标准答案对账）都跑在真 PG16 上，
   每用例开始前 `TRUNCATE` 4 张业务表再播种；
3. pytest 头部与结尾会打印 `crm-test-backend: PostgreSQL 16 真服务器 ...` 自证后端；
4. 结束后停止并清理临时集群，日志末尾追加集群说明与 pytest 退出码。

用法：
    CRM_PG_BIN=C:/pg16/pgsql/bin python scripts/pg_test_run.py
    python scripts/pg_test_run.py --port 55437 --db crm2816_test --out evidence/tests.txt
    python scripts/pg_test_run.py --keep          # 保留 var/pgdata-test2816 便于排查

依赖：本机 PostgreSQL 16 的 bin 目录（initdb / pg_ctl / createdb / pg_isready / postgres）。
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
DEFAULT_OUT = ROOT / "evidence" / "tests.txt"
DATADIR = ROOT / "var" / "pgdata-test2816"
LOGFILE = ROOT / "var" / "pg-test.log"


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


def _exe(bin_dir: Path, name: str) -> str:
    return str(bin_dir / (f"{name}.exe" if os.name == "nt" else name))


def start_server(bin_dir: Path, port: int) -> None:
    if DATADIR.exists():
        shutil.rmtree(DATADIR)
    DATADIR.parent.mkdir(parents=True, exist_ok=True)
    init = subprocess.run(
        [_exe(bin_dir, "initdb"), "-D", str(DATADIR), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if init.returncode != 0:
        raise SystemExit(f"initdb 失败：\n{init.stdout}\n{init.stderr}")

    # pg_ctl 会派生 postgres 进程并继承句柄：不能接管道（父进程会等不到 EOF），
    # 服务端日志交给 -l，pg_ctl 自身输出丢弃。
    start = subprocess.run(
        [_exe(bin_dir, "pg_ctl"), "-D", str(DATADIR), "-l", str(LOGFILE), "-o", f"-p {port} -h 127.0.0.1", "-w", "start"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    if start.returncode != 0:
        detail = LOGFILE.read_text(encoding="utf-8", errors="replace") if LOGFILE.exists() else ""
        raise SystemExit(f"pg_ctl start 失败（端口 {port} 可能被占用），见 {LOGFILE}：\n{detail[-1000:]}")

    for _ in range(40):
        ready = subprocess.run(
            [_exe(bin_dir, "pg_isready"), "-h", "127.0.0.1", "-p", str(port), "-U", "postgres"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if ready.returncode == 0:
            return
        time.sleep(0.5)
    raise SystemExit("PostgreSQL 未在 20 秒内就绪")


def stop_server(bin_dir: Path, keep: bool) -> None:
    subprocess.run(
        [_exe(bin_dir, "pg_ctl"), "-D", str(DATADIR), "-m", "fast", "-w", "stop"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    if not keep and DATADIR.exists():
        shutil.rmtree(DATADIR, ignore_errors=True)


def append_footer(out: Path, lines: list[str]) -> None:
    if out.exists():
        with out.open("a", encoding="utf-8") as handle:
            handle.write("\n" + "\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="在临时 PostgreSQL 16 集群上跑全量 pytest")
    parser.add_argument("--port", type=int, default=55437)
    parser.add_argument("--db", default="crm2816_test")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--keep", action="store_true", help="保留 var/pgdata-test2816 便于排查")
    args = parser.parse_args()

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    bin_dir = pg_bin()
    version_line = subprocess.run(
        [_exe(bin_dir, "postgres"), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    ).stdout.strip()
    print(f"[pg_test_run] {version_line}; bin={bin_dir}; port={args.port}; db={args.db}")

    start_server(bin_dir, args.port)
    url = f"postgresql+psycopg://postgres@127.0.0.1:{args.port}/{args.db}"
    exit_code = 1
    try:
        createdb = subprocess.run(
            [_exe(bin_dir, "createdb"), "-h", "127.0.0.1", "-p", str(args.port), "-U", "postgres", args.db],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if createdb.returncode != 0:
            raise SystemExit(f"createdb {args.db} 失败：{createdb.stderr.strip()}")

        env = {
            **os.environ,
            "CRM_TEST_DATABASE_URL": url,
            "CRM_PG_BIN": str(bin_dir),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run_tests.py"), "--out", str(out)],
            cwd=ROOT,
            env=env,
        )
        exit_code = proc.returncode
    finally:
        stop_server(bin_dir, args.keep)

    append_footer(
        out,
        [
            f"# 本次运行的后端: 临时 {version_line} 实例 127.0.0.1:{args.port}（数据库 {args.db}，跑完即停）",
            f"# pytest 退出码: {exit_code}",
        ],
    )
    print(f"[pg_test_run] pytest exit code: {exit_code}; 日志: {out}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
