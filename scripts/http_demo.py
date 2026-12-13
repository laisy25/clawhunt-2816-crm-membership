"""真实 HTTP 演示（S2-CRM-019）：起 uvicorn + 真 PostgreSQL，逐条打四条验收场景。

与 pytest 的区别：这里走真实网络栈（uvicorn + httpx），不是 TestClient，
因此能证明「JSON 信封、状态码、UTC 时间戳」在真实服务器上同样成立。

前置：
    1) 已针对目标库执行 alembic upgrade head；
    2) uvicorn 已启动：CRM_DATABASE_URL=... uvicorn app.main:create_app --factory --port 18080

用法：
    CRM_DATABASE_URL=postgresql+psycopg://user@db:5432/member_space \
    CRM_DEMO_BASE_URL=http://<uvicorn-host>:<port> \
    python scripts/http_demo.py

结果写 evidence/http-demo.txt；任何一条与期望不符则退出码 1。
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import delete

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crm.db import build_engine, build_session_factory  # noqa: E402
from crm.models import Company, Contract, ContractStatus  # noqa: E402

EVIDENCE = ROOT / "evidence" / "http-demo.txt"
BASE_URL = os.environ.get("CRM_DEMO_BASE_URL", "http://127.0.0.1:18080")
DATABASE_URL = os.environ.get("CRM_DATABASE_URL")
TODAY = datetime.now(timezone.utc).date()

ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
OTHER_ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")
USER = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001")
SITE = uuid.UUID("cccccccc-0000-4000-8000-000000000001")
COMPANY = uuid.UUID("dddddddd-0000-4000-8000-00000000000a")
CONTRACT_ACTIVE = uuid.UUID("eeeeeeee-0000-4000-8000-0000000000a2")

PERMISSIONS = "crm.membership.read,crm.membership.write,crm.membership.status"
HEADERS = {
    "X-User-Id": str(USER),
    "X-Org-Id": str(ORG),
    "X-Site-Id": str(SITE),
    "X-Permissions": PERMISSIONS,
}

LINES: list[str] = []
FAILURES: list[str] = []


def say(text: str = "") -> None:
    print(text)
    LINES.append(text)


def seed() -> None:
    engine = build_engine(DATABASE_URL or "")
    factory = build_session_factory(engine)
    now = datetime.now(timezone.utc)
    with factory() as session:
        session.execute(delete(Contract))
        session.execute(delete(Company))
        session.add(Company(id=COMPANY, org_id=ORG, site_id=SITE, name="虚构企业甲", created_at=now, updated_at=now))
        session.add(
            Contract(
                id=CONTRACT_ACTIVE,
                org_id=ORG,
                site_id=SITE,
                company_id=COMPANY,
                contract_no="HT-2026-0002",
                status=ContractStatus.active,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    engine.dispose()


def call(client: httpx.Client, label: str, method: str, path: str, *, body: dict | None = None, headers=None) -> dict:
    where = headers if headers is not None else HEADERS
    response = client.request(method, path, json=body, headers=where)
    sample = body if body is None else json.dumps(body, ensure_ascii=False)
    say(f"$ {method} {path}")
    if body is not None:
        say(f"  body: {sample[:220]}")
    if headers is None or headers != HEADERS:
        say(f"  headers: {json.dumps(where, ensure_ascii=False)}")
    text = response.text if len(response.text) <= 460 else response.text[:460] + "…"
    say(f"  -> {response.status_code} {text}")
    say()
    return {"status": response.status_code, "body": response.json() if response.content else None, "text": response.text}


def expect(label: str, actual, expected) -> None:
    if actual != expected:
        FAILURES.append(f"{label}: 期望 {expected!r} 实际 {actual!r}")
        say(f"  !! {label}: 期望 {expected!r} 实际 {actual!r}")
        say()


def main() -> int:
    if not DATABASE_URL:
        raise SystemExit("请通过 CRM_DATABASE_URL 指定已迁移的数据库")
    stamp = datetime.now(timezone.utc)
    say(f"# S2-CRM-019 真实 HTTP 演示")
    say(f"# base_url = {BASE_URL}")
    say(f"# db       = {DATABASE_URL}")
    say(f"# utc      = {stamp.isoformat().replace('+00:00', 'Z')}")
    say(f"# 业务「今天」= {TODAY.isoformat()}（演示数据按此日期构造，便于读边界）")
    say()

    seed()
    # trust_env=False：本机演示不走系统代理，也避开 NO_PROXY 里 "[::1]" 这类
    # 非 URL 条目在部分 httpx 版本上解析失败的问题。
    with httpx.Client(base_url=BASE_URL, timeout=10.0, trust_env=False) as client:
        healthy = client.get("/healthz")
        say(f"$ GET /healthz -> {healthy.status_code} {healthy.text}")
        say()

        # ---- 验收 4：档位与席位 ----
        say("## 验收 4：flex 档位 seat_count=0 可保存；standard/premium/strategic 返回 422")
        say()
        flex = call(
            client,
            "flex-0",
            "POST",
            "/api/crm/memberships",
            body={
                "company_id": str(COMPANY),
                "tier": "flex",
                "seat_count": 0,
                "annual_fee_fen": 0,
                "start_date": (TODAY - timedelta(days=10)).isoformat(),
                "end_date": (TODAY + timedelta(days=200)).isoformat(),
            },
        )
        expect("flex seat_count=0 保存", flex["status"], 201)
        expect("flex seat_count=0 回显", flex["body"]["seat_count"], 0)

        for tier in ("standard", "premium", "strategic"):
            bad = call(
                client,
                f"{tier}-0",
                "POST",
                "/api/crm/memberships",
                body={
                    "company_id": str(COMPANY),
                    "tier": tier,
                    "seat_count": 0,
                    "annual_fee_fen": 123456,
                    "start_date": TODAY.isoformat(),
                    "end_date": (TODAY + timedelta(days=30)).isoformat(),
                },
            )
            expect(f"{tier} seat_count=0 拒绝", bad["status"], 422)
            expect(f"{tier} seat_count=0 code", bad["body"].get("code"), "CRM_MEMBERSHIP_SEAT_COUNT")

        # ---- 验收 1：边界派生（start 当天 / end 当天 / end 前 30 天 / 31 天）----
        say("## 验收 1：四个日期边界经真实接口派生（today={}）".format(TODAY.isoformat()))
        say()
        boundaries = [
            ("pending（start = today+10）", TODAY + timedelta(days=10), TODAY + timedelta(days=40), "pending"),
            ("active（start 当天，end = today+40）", TODAY, TODAY + timedelta(days=40), "active"),
            ("active（end 前第 31 天）", TODAY - timedelta(days=100), TODAY + timedelta(days=31), "active"),
            ("expiring（end 前第 30 天，正好 N 天）", TODAY - timedelta(days=100), TODAY + timedelta(days=30), "expiring"),
            ("expiring（end 当天，差 0 天）", TODAY - timedelta(days=100), TODAY, "expiring"),
            ("expired（end = today-1）", TODAY - timedelta(days=30), TODAY - timedelta(days=1), "expired"),
            ("pending（start=end=today+40，1 天期限）", TODAY + timedelta(days=40), TODAY + timedelta(days=40), "pending"),
        ]
        for label, start, end, expected in boundaries:
            created = call(
                client,
                label,
                "POST",
                "/api/crm/memberships",
                body={
                    "company_id": str(COMPANY),
                    "tier": "standard",
                    "seat_count": 2,
                    "annual_fee_fen": 1200000,
                    "start_date": start.isoformat(),
                    "end_date": end.isoformat(),
                },
            )
            expect(f"{label} status", created["status"], 201)
            if created["status"] == 201:
                expect(f"{label} 派生", created["body"]["status"], expected)

        # ---- 验收 2：suspend 后 resume 按当天重派生 ----
        say("## 验收 2：suspend 后 resume，状态按当天日期重新派生（不回到 active）")
        say()
        near_end = call(
            client,
            "suspend-resume",
            "POST",
            "/api/crm/memberships",
            body={
                "company_id": str(COMPANY),
                "tier": "premium",
                "seat_count": 3,
                "annual_fee_fen": 5000000,
                "start_date": (TODAY - timedelta(days=100)).isoformat(),
                "end_date": (TODAY + timedelta(days=5)).isoformat(),
            },
        )
        expect("建单状态 = expiring", near_end["body"]["status"], "expiring")
        membership_id = near_end["body"]["id"]
        suspended = call(
            client,
            "suspend",
            "POST",
            f"/api/crm/memberships/{membership_id}/status",
            body={"action": "suspend", "reason": "合同复核"},
        )
        expect("suspend 后 = suspended", suspended["body"]["status"], "suspended")
        resumed = call(
            client,
            "resume",
            "POST",
            f"/api/crm/memberships/{membership_id}/status",
            body={"action": "resume"},
        )
        expect("resume 后按当天重派生", resumed["body"]["status"], "expiring")

        # ---- 验收 3：expired 执行 terminate → 409 ----
        say("## 验收 3：对 expired 会籍执行 terminate 返回 409，details 列出允许动作")
        say()
        expired = call(
            client,
            "expired-terminate",
            "POST",
            "/api/crm/memberships",
            body={
                "company_id": str(COMPANY),
                "tier": "standard",
                "seat_count": 1,
                "annual_fee_fen": 100,
                "start_date": (TODAY - timedelta(days=60)).isoformat(),
                "end_date": (TODAY - timedelta(days=2)).isoformat(),
            },
        )
        expect("建单状态 = expired", expired["body"]["status"], "expired")
        conflict = call(
            client,
            "terminate-expired",
            "POST",
            f"/api/crm/memberships/{expired['body']['id']}/status",
            body={"action": "terminate", "reason": "已到期"},
        )
        expect("terminate expired = 409", conflict["status"], 409)
        expect("code", conflict["body"].get("code"), "CRM_MEMBERSHIP_INVALID_ACTION")
        expect("allowed_actions", conflict["body"].get("details", {}).get("allowed_actions"), [])

        # ---- 统一信封与失败关闭 ----
        say("## 统一 JSON 信封：404 / 405 / 401 / 越界整数 / 日历上界")
        say()
        not_found = call(client, "404", "GET", "/api/crm/not-a-route")
        expect("404 信封 code", not_found["body"].get("code"), "CRM_HTTP_NOT_FOUND")
        wrong_method = call(client, "405", "DELETE", f"/api/crm/memberships/{membership_id}")
        expect("405 信封 code", wrong_method["body"].get("code"), "CRM_HTTP_METHOD_NOT_ALLOWED")

        no_org = call(
            client,
            "401",
            "GET",
            f"/api/crm/memberships/{membership_id}",
            headers={"X-User-Id": str(USER), "X-Permissions": PERMISSIONS},
        )
        expect("缺 X-Org-Id 失败关闭", no_org["status"], 401)

        too_big = call(
            client,
            "bigint",
            "POST",
            "/api/crm/memberships",
            body={
                "company_id": str(COMPANY),
                "tier": "standard",
                "seat_count": 1,
                "annual_fee_fen": 2**63,
                "start_date": TODAY.isoformat(),
                "end_date": (TODAY + timedelta(days=10)).isoformat(),
            },
        )
        expect("超 BIGINT 年费 = 422", too_big["status"], 422)
        expect("超 BIGINT code", too_big["body"].get("code"), "CRM_MEMBERSHIP_FEE_INVALID")

        calendar_max = call(
            client,
            "date-max",
            "POST",
            "/api/crm/memberships",
            body={
                "company_id": str(COMPANY),
                "tier": "standard",
                "seat_count": 1,
                "annual_fee_fen": 100,
                "start_date": "9999-12-01",
                "end_date": "9999-12-31",
            },
        )
        expect("日历上界不 500", calendar_max["status"], 201)

        # ---- 时间戳 UTC ----
        say("## 时间戳统一 UTC（Z 结尾）")
        detail = call(client, "detail", "GET", f"/api/crm/memberships/{membership_id}")
        for field in ("created_at", "updated_at", "status_changed_at"):
            value = detail["body"][field]
            expect(f"{field} 以 Z 结尾", value.endswith("Z") if isinstance(value, str) else False, True)
            expect(f"{field} 无 +00:00", "+00:00" in str(value), False)

        logs = call(client, "logs", "GET", f"/api/crm/memberships/{membership_id}/status-logs")
        expect("审计条数（suspend+resume）", len(logs["body"]), 2)

    say()
    if FAILURES:
        say(f"结论: 失败 {len(FAILURES)} 条")
        for item in FAILURES:
            say(f"  - {item}")
    else:
        say("结论: 四条验收场景与信封/失败关闭/UTC 全部符合预期")
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
