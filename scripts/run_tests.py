"""跑 pytest 并把完整输出写入 evidence/*.txt（UTF-8，无 BOM）。

用法：
    python scripts/run_tests.py [--out evidence/tests.txt] [pytest 额外参数]

后端由环境变量决定（见 tests/conftest.py）：
- 设置 `CRM_TEST_DATABASE_URL`：用例跑在真实 PostgreSQL 16 上，pytest 会话启动时先
  执行 Alembic `upgrade head`；日志头部会写明后端与脱敏后的连接串；
- 未设置：回退 SQLite（每用例独立临时库），日志头部同样写明。

退出码与 pytest 一致，便于本地或 CI 直接使用。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "evidence" / "tests.txt"
PG_URL_ENV = "CRM_TEST_DATABASE_URL"


def _mask(url: str) -> str:
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # pragma: no cover - 防御性分支
        return "<unparsable-url>"


def main() -> int:
    parser = argparse.ArgumentParser(description="跑 pytest 并落盘原始日志")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="日志输出路径（默认 evidence/tests.txt）")
    known, extra = parser.parse_known_args()

    out = Path(known.out)
    if not out.is_absolute():
        out = ROOT / out
    pytest_args = ["-m", "pytest", "-v", *extra]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    test_url = (os.environ.get(PG_URL_ENV) or "").strip()
    if test_url:
        header = f"$ {PG_URL_ENV}={_mask(test_url)} python {' '.join(pytest_args)}\n"
        header += (
            "# 测试后端: PostgreSQL 16（pytest 会话启动执行 alembic upgrade head；"
            "每用例 TRUNCATE 后播种；后端自证见 crm-test-backend 行）\n\n"
        )
    else:
        header = f"$ python {' '.join(pytest_args)}\n"
        header += "# 测试后端: SQLite 回退（未设置 CRM_TEST_DATABASE_URL；每用例独立临时库）\n\n"

    result = subprocess.run(
        [sys.executable, *pytest_args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    output = (result.stdout or "") + (result.stderr or "")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(header + output, encoding="utf-8")
    print(output)
    print(f"[run_tests] exit code: {result.returncode}; 日志: {out}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
