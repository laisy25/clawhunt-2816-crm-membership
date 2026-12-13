"""跑 pytest 并把完整输出写入 evidence/tests.txt（UTF-8，无 BOM）。

用法：python scripts/run_tests.py [pytest 额外参数]
退出码与 pytest 一致，便于本地或 CI 直接使用。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "tests.txt"


def main() -> int:
    args = [sys.executable, "-m", "pytest", "-v", *sys.argv[1:]]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env=env)
    output = (result.stdout or "") + (result.stderr or "")
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    header = f"$ python {' '.join(args[1:])}\n\n"
    EVIDENCE.write_text(header + output, encoding="utf-8")
    print(output)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
