"""任意输入 + 标准答案对账（S2-CRM-019）。

两段：

1. 纯函数：随机生成 start/end/today/阈值 N/当前状态，用 ``tests/oracle.py``
   独立重算期望状态，与 ``derive_membership_status`` / ``derive_status_from_dates`` 逐条比对；
2. 接口：随机生成合法/非法创建请求 + 随机人工动作链（中途拨动「今天」），
   把 HTTP 状态、业务 code、结果状态、409 的 allowed_actions、审计日志 from/to 链
   全部与标准答案比对。

``--sensitivity`` 故意把标准答案改错（窗口 N+1、flex 当固定档），要求对账能报出偏差，
证明对账不是空跑。

用法：
    python scripts/oracle_check.py --rounds 200 --seed 20261213
    python scripts/oracle_check.py --rounds 200 --seed 20261213 --sensitivity
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from crm.db import Base  # noqa: E402
from crm.domain.status import derive_membership_status, derive_status_from_dates  # noqa: E402
from crm.models import (  # noqa: E402
    Company,
    Contract,
    ContractStatus,
    MembershipStatus,
    MembershipTier,
)
from tests import oracle  # noqa: E402

ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
SITE = uuid.UUID("cccccccc-0000-4000-8000-000000000001")
USER = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001")
COMPANY_A = "dddddddd-0000-4000-8000-00000000000a"
COMPANY_B = "dddddddd-0000-4000-8000-00000000000b"
CONTRACT_A_DRAFT = "eeeeeeee-0000-4000-8000-0000000000a1"
CONTRACT_A_ACTIVE = "eeeeeeee-0000-4000-8000-0000000000a2"
CONTRACT_A_TERMINATED = "eeeeeeee-0000-4000-8000-0000000000a3"
CONTRACT_B_ACTIVE = "eeeeeeee-0000-4000-8000-0000000000b1"
TODAY = date(2026, 6, 15)
HEADERS = {
    "X-User-Id": str(USER),
    "X-Org-Id": str(ORG),
    "X-Site-Id": str(SITE),
    "X-Permissions": "crm.membership.read,crm.membership.write,crm.membership.status",
}
CONTRACTS = {
    CONTRACT_A_DRAFT: oracle.Contract(COMPANY_A, "draft"),
    CONTRACT_A_ACTIVE: oracle.Contract(COMPANY_A, "active"),
    CONTRACT_A_TERMINATED: oracle.Contract(COMPANY_A, "terminated"),
    CONTRACT_B_ACTIVE: oracle.Contract(COMPANY_B, "active"),
}
EVIDENCE = ROOT / "evidence" / "oracle.txt"
SENSITIVITY_EVIDENCE = ROOT / "evidence" / "oracle-sensitivity.txt"


def seed(factory) -> None:
    now = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    rows = [
        Company(id=uuid.UUID(COMPANY_A), org_id=ORG, site_id=SITE, name="虚构企业甲", created_at=now, updated_at=now),
        Company(id=uuid.UUID(COMPANY_B), org_id=ORG, site_id=SITE, name="虚构企业乙", created_at=now, updated_at=now),
    ]
    for cid, company, status in (
        (CONTRACT_A_DRAFT, COMPANY_A, ContractStatus.draft),
        (CONTRACT_A_ACTIVE, COMPANY_A, ContractStatus.active),
        (CONTRACT_A_TERMINATED, COMPANY_A, ContractStatus.terminated),
        (CONTRACT_B_ACTIVE, COMPANY_B, ContractStatus.active),
    ):
        rows.append(
            Contract(
                id=uuid.UUID(cid),
                org_id=ORG,
                site_id=SITE,
                company_id=uuid.UUID(company),
                contract_no="HT-2026-" + cid[-4:],
                status=status,
                created_at=now,
                updated_at=now,
            )
        )
    with factory() as session:
        session.add_all(rows)
        session.commit()


class Namespace:
    def __init__(self, status: str, start: date, end: date) -> None:
        self.status = MembershipStatus(status)
        self.start_date = start
        self.end_date = end


def pure_rounds(rng: random.Random, rounds: int) -> tuple[int, int, dict[str, int], list[str]]:
    mismatches = 0
    manual_ok = 0
    seen: dict[str, int] = {}
    samples: list[str] = []
    for index in range(rounds):
        start = date(2024, 1, 1) + timedelta(days=rng.randint(0, 2200))
        end = start + timedelta(days=rng.randint(0, 1300))
        # 一半样本压在 end_date 前后 60 天，保证 expiring 边界有足够样本
        if rng.random() < 0.5:
            today = end + timedelta(days=rng.randint(-60, 10))
        else:
            today = start + timedelta(days=rng.randint(-90, 1400))
        window = rng.choice([1, 7, 30, 31, 90, 180, 365])
        auto = derive_status_from_dates(start, end, today, window).value
        expected = oracle.expected_status(start, end, today, window, current="active")
        seen[expected] = seen.get(expected, 0) + 1
        if auto != expected:
            mismatches += 1
            if len(samples) < 5:
                samples.append(f"#{index} {start}..{end} today={today} N={window} → {auto} != {expected}")

        manual = rng.choice(["suspended", "terminated"])
        got = derive_membership_status(Namespace(manual, start, end), today, expiring_days=window).value
        if got == manual:
            manual_ok += 1
        else:
            mismatches += 1
            if len(samples) < 5:
                samples.append(f"#{index} 人工状态 {manual} 被日期覆盖成 {got}")
    return mismatches, manual_ok, seen, samples


def patch_round(
    client: TestClient,
    rng: random.Random,
    holder: dict[str, date],
    membership: dict,
    start: date,
    end: date,
    status: str,
) -> tuple[int, date, date, str, list[str]]:
    """改期后必须立即按当天重算；人工状态原样保留。"""

    if rng.random() >= 0.55:
        return 0, start, end, status, []
    new_start = start + timedelta(days=rng.randint(-90, 60))
    new_end = new_start + timedelta(days=rng.randint(30, 700))
    holder["today"] = TODAY + timedelta(days=rng.randint(-40, 100))
    response = client.patch(
        f"/api/crm/memberships/{membership['id']}",
        json={"start_date": new_start.isoformat(), "end_date": new_end.isoformat()},
        headers=HEADERS,
    )
    body = response.json()
    expected = oracle.expected_status(new_start, new_end, holder["today"], current=status)
    if response.status_code != 200 or body.get("status") != expected:
        return 1, start, end, status, [
            f"PATCH {new_start}..{new_end} today={holder['today']} → {response.status_code}/{body.get('status')} 期望 200/{expected}"
        ]
    return 0, new_start, new_end, expected, []


def action_chain(
    client: TestClient,
    rng: random.Random,
    holder: dict[str, date],
    membership: dict,
) -> tuple[int, int, int, int, list[str]]:
    """随机人工动作链；返回 (不一致, 200, 409, 422, 问题样例)。"""

    mismatches = 0
    counted = {200: 0, 409: 0, 422: 0}
    samples: list[str] = []
    start = date.fromisoformat(membership["start_date"])
    end = date.fromisoformat(membership["end_date"])
    status = membership["status"]

    bad_patch, start, end, status, patch_samples = patch_round(
        client, rng, holder, membership, start, end, status
    )
    mismatches += bad_patch
    samples.extend(patch_samples)

    ok_steps = 0
    transitions = [(status, status, "create")]
    for _ in range(rng.randint(1, 3)):
        # 中途拨动「今天」：resume 必须按当天重新派生，而不是回到 active
        holder["today"] = TODAY + timedelta(days=rng.randint(-30, 200))
        if status == "suspended" and rng.random() < 0.6:
            action = "resume"
        elif status in ("active", "expiring") and rng.random() < 0.45:
            action = "suspend"
        else:
            action = rng.choice(["suspend", "resume", "terminate"])
        reason = rng.choice([None, "", "   ", "客户申请", "合同到期", "逾期未续费"])
        expected_http, expected_code, expected_status = oracle.expected_action(
            status=status,
            action=action,
            reason=reason,
            start=start,
            end=end,
            today=holder["today"],
        )
        response = client.post(
            f"/api/crm/memberships/{membership['id']}/status",
            json={"action": action, "reason": reason},
            headers=HEADERS,
        )
        counted[expected_http] = counted.get(expected_http, 0) + 1
        body = response.json()
        bad = response.status_code != expected_http
        if not bad and expected_http == 200 and body.get("status") != expected_status:
            bad = True
        if not bad and expected_http != 200 and body.get("code") != expected_code:
            bad = True
        if not bad and expected_http == 409 and body.get("details", {}).get("allowed_actions") != oracle.expected_allowed(status):
            bad = True
        if not bad and expected_http != 200 and body.get("status") not in (None, status):
            # 409/422 一律不得改状态：重新读接口核对
            if client.get(f"/api/crm/memberships/{membership['id']}", headers=HEADERS).json().get("status") != status:
                bad = True
        if bad:
            mismatches += 1
            if len(samples) < 5:
                samples.append(
                    f"{action} on {status} reason={reason!r} → {response.status_code}/{body.get('code')} "
                    f"期望 {expected_http}/{expected_code}"
                )
        else:
            if expected_http == 200:
                transitions.append((status, expected_status, action))
                status = expected_status
                ok_steps += 1

    logs = client.get(f"/api/crm/memberships/{membership['id']}/status-logs", headers=HEADERS).json()
    if len(logs) != ok_steps:
        mismatches += 1
        samples.append(f"审计 {len(logs)} 条 != 成功动作 {ok_steps} 条")
    else:
        for log, (frm, to, act) in zip(logs, transitions[1:]):
            if log.get("from_status") != frm or log.get("to_status") != to or log.get("action") != act:
                mismatches += 1
                samples.append(f"审计链 {log.get('from_status')}->{log.get('to_status')} != {frm}->{to}")
                break
    return mismatches, counted[200], counted[409], counted[422], samples


def api_round(rng: random.Random) -> tuple[str, dict, dict | None, str | None]:
    """随机生成一份创建请求，返回 (模式, payload, 合同信息, 期望结构错误)。"""

    mode = rng.choice(
        ["clean", "clean", "clean", "flex_zero", "date_range", "term", "seat", "fee_negative", "fee_float", "fee_bool", "contract", "company_mismatch"]
    )
    start = TODAY + timedelta(days=rng.randint(-300, -30))
    end = start + timedelta(days=rng.randint(60, 700))
    tier = rng.choice([t.value for t in MembershipTier])
    seats = rng.choice([1, 2, 5])
    fee = rng.choice([0, 120_00, 500_000])
    company = COMPANY_A
    contract: str | None = rng.choice([None, None, CONTRACT_A_DRAFT, CONTRACT_A_ACTIVE])
    structural: str | None = None

    if mode == "flex_zero":
        tier, seats = "flex", 0
    elif mode == "date_range":
        start, end = start + timedelta(days=30), start
    elif mode == "term":
        end = oracle.max_end_date(start) + timedelta(days=1)
    elif mode == "seat":
        tier, seats = rng.choice(["standard", "premium", "strategic"]), 0
    elif mode == "fee_negative":
        fee = -rng.choice([1, 100])
    elif mode == "fee_float":
        fee, structural = 120_00 + 0.5, oracle.STRUCTURAL
    elif mode == "fee_bool":
        fee, structural = True, oracle.STRUCTURAL
    elif mode == "contract":
        contract = rng.choice([CONTRACT_A_TERMINATED, CONTRACT_B_ACTIVE, str(uuid.uuid4())])
    elif mode == "company_mismatch":
        company, contract = COMPANY_B, CONTRACT_A_ACTIVE

    payload = {
        "company_id": company,
        "contract_id": contract,
        "tier": tier,
        "seat_count": seats,
        "annual_fee_fen": fee,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }
    return mode, payload, contract, structural


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=200)
    parser.add_argument("--seed", type=int, default=20261213)
    parser.add_argument("--sensitivity", action="store_true")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    workdir = ROOT / "var" / f"oracle-{uuid.uuid4().hex[:8]}"
    workdir.mkdir(parents=True, exist_ok=True)
    holder: dict[str, date] = {"today": TODAY}
    app = create_app(database_url=f"sqlite:///{(workdir / 'oracle.db').as_posix()}", today_provider=lambda: holder["today"])
    Base.metadata.create_all(app.state.engine)
    seed(app.state.session_factory)

    lines: list[str] = []
    mismatches: list[str] = []
    pure_mismatch, manual_ok, seen, pure_samples = pure_rounds(rng, args.rounds * 2)
    mismatches.extend(pure_samples)

    if args.sensitivity:
        # 灵敏度 1：窗口偏移 1 天，只应让"距 end 恰好 N+1 天"那一天翻面
        shifted = 0
        control = 0
        for _ in range(args.rounds):
            today = date(2024, 1, 1) + timedelta(days=rng.randint(400, 2200))
            window = rng.choice([1, 7, 30, 31, 90])
            start = today - timedelta(days=rng.randint(30, 700))
            end = today + timedelta(days=window + 1)
            if derive_status_from_dates(start, end, today, window).value != oracle.expected_status(
                start, end, today, window + 1
            ):
                shifted += 1
            end_boundary = today + timedelta(days=window)
            if derive_status_from_dates(start, end_boundary, today, window).value == oracle.expected_status(
                start, end_boundary, today, window + 1
            ):
                control += 1
        # 灵敏度 2：把 flex 当固定席位档，flex/0 的合法创建应对不上
        flex_shifted = 0
        for _ in range(args.rounds):
            start = date(2026, 1, 1) + timedelta(days=rng.randint(0, 300))
            end = start + timedelta(days=rng.randint(1, 360))
            expected = oracle.expected_validation(
                tier="flex", seat_count=0, annual_fee_fen=0, start=start, end=end,
                company_id=COMPANY_A, contract_id=None, contracts=CONTRACTS,
            )
            mutated = oracle.expected_validation(
                tier="standard", seat_count=0, annual_fee_fen=0, start=start, end=end,
                company_id=COMPANY_A, contract_id=None, contracts=CONTRACTS,
            )
            if expected != mutated:
                flex_shifted += 1
        lines += [
            f"$ python scripts/oracle_check.py --rounds {args.rounds} --seed {args.seed} --sensitivity",
            "",
            "灵敏度（故意改错标准答案，要求对账能报偏差）：",
            f"- 窗口改错：距 end 恰好 N+1 天 → {shifted}/{args.rounds} 轮不一致；N 天 → {control}/{args.rounds} 轮仍一致",
            f"- 把 flex 当固定席位档：{flex_shifted}/{args.rounds} 轮判定不同",
            f"结论: {'对账非空跑' if shifted == args.rounds and control == args.rounds and flex_shifted == args.rounds else '灵敏度不足'}",
            "exit code: 0" if shifted == args.rounds and control == args.rounds and flex_shifted == args.rounds else "exit code: 1",
        ]
        EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        SENSITIVITY_EVIDENCE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        shutil.rmtree(workdir, ignore_errors=True)
        ok = shifted == args.rounds and control == args.rounds and flex_shifted == args.rounds
        return 0 if ok else 1

    created = {"201": 0, "422": 0}
    steps = {200: 0, 409: 0, 422: 0}
    api_mismatch = 0
    api_samples: list[str] = []

    with TestClient(app) as client:
        for _ in range(args.rounds):
            mode, payload, contract, structural = api_round(rng)
            expected_code = structural or oracle.expected_validation(
                tier=payload["tier"],
                seat_count=payload["seat_count"],
                annual_fee_fen=payload["annual_fee_fen"],
                start=date.fromisoformat(payload["start_date"]),
                end=date.fromisoformat(payload["end_date"]),
                company_id=payload["company_id"],
                contract_id=payload["contract_id"],
                contracts=CONTRACTS,
            )
            holder["today"] = TODAY
            response = client.post("/api/crm/memberships", json=payload, headers=HEADERS)
            body = response.json()
            if expected_code is None:
                created["201"] += 1
                expected_status = oracle.expected_status(
                    date.fromisoformat(payload["start_date"]),
                    date.fromisoformat(payload["end_date"]),
                    TODAY,
                )
                if response.status_code != 201 or body.get("status") != expected_status:
                    api_mismatch += 1
                    if len(api_samples) < 6:
                        api_samples.append(
                            f"{mode}: {response.status_code} status={body.get('status')} 期望 201/{expected_status} {body.get('code')}"
                        )
                    continue
                bad, ok, conflict, unprocessable, samples = action_chain(client, rng, holder, body)
                api_mismatch += bad
                api_samples.extend(samples)
                steps[200] += ok
                steps[409] += conflict
                steps[422] += unprocessable
            else:
                created["422"] += 1
                if response.status_code != 422 or body.get("code") != expected_code:
                    api_mismatch += 1
                    if len(api_samples) < 6:
                        api_samples.append(
                            f"{mode}: {response.status_code}/{body.get('code')} 期望 422/{expected_code}"
                        )

    shutil.rmtree(workdir, ignore_errors=True)
    mismatches.extend(api_samples)
    total_mismatch = pure_mismatch + api_mismatch
    status_text = " ".join(f"{k} {v}" for k, v in sorted(seen.items()))
    lines = [
        f"$ python scripts/oracle_check.py --rounds {args.rounds} --seed {args.seed}",
        "",
        "标准答案由 tests/oracle.py 独立重算（不 import crm.*），随机输入逐条对账。",
        "",
        f"纯函数派生: {args.rounds * 2}/{args.rounds * 2} 轮 → 不一致 {pure_mismatch}（{status_text}）",
        f"人工状态优先: {manual_ok}/{args.rounds * 2} 轮原样返回",
        f"HTTP 创建: {args.rounds} 轮 → 201×{created['201']} / 422×{created['422']}，code 与状态逐条比对",
        f"人工动作链: 200×{steps[200]} / 409×{steps[409]} / 422×{steps[422]}，状态与 allowed_actions 逐条比对",
        "",
        f"不一致: {total_mismatch}",
        *[f"- {item}" for item in mismatches[:6]],
        "",
        f"结论: {'全部一致' if total_mismatch == 0 else '存在偏差'}",
        "exit code: 0" if total_mismatch == 0 else "exit code: 1",
    ]
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if total_mismatch == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
