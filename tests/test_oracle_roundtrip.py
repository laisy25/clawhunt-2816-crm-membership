"""标准答案对账并入 pytest（固定种子，可重复）。

与 `scripts/oracle_check.py` 同一套标准答案（`tests/oracle.py`，不 import crm.*）：
- 纯函数：300 组随机日期与窗口；
- 接口：25 组随机创建请求（含 5 类 422 与合法创建），合法创建再随机做一次人工动作，
  逐条比对 HTTP 状态、code、结果状态与 409 的 allowed_actions。
"""

from __future__ import annotations

import random
import uuid
from datetime import date, timedelta

from crm.domain.status import derive_status_from_dates
from tests import oracle
from tests.conftest import (
    COMPANY_A,
    COMPANY_B,
    CONTRACT_A_ACTIVE,
    CONTRACT_A_DRAFT,
    CONTRACT_A_TERMINATED,
    CONTRACT_B_ACTIVE,
    auth_headers,
)

CONTRACTS = {
    str(CONTRACT_A_DRAFT): oracle.Contract(str(COMPANY_A), "draft"),
    str(CONTRACT_A_ACTIVE): oracle.Contract(str(COMPANY_A), "active"),
    str(CONTRACT_A_TERMINATED): oracle.Contract(str(COMPANY_A), "terminated"),
    str(CONTRACT_B_ACTIVE): oracle.Contract(str(COMPANY_B), "active"),
}
TODAY = date(2026, 6, 15)


def _random_dates(rng: random.Random) -> tuple[date, date, date]:
    start = date(2024, 1, 1) + timedelta(days=rng.randint(0, 2200))
    end = start + timedelta(days=rng.randint(0, 1300))
    if rng.random() < 0.5:
        today = end + timedelta(days=rng.randint(-60, 10))
    else:
        today = start + timedelta(days=rng.randint(-90, 1400))
    return start, end, today


def test_oracle_matches_pure_derivation() -> None:
    rng = random.Random(2816)
    for index in range(300):
        start, end, today = _random_dates(rng)
        window = rng.choice([1, 7, 30, 31, 90])
        got = derive_status_from_dates(start, end, today, window).value
        assert got == oracle.expected_status(start, end, today, window), (index, start, end, today, window)


def test_oracle_matches_api_random_payloads(env) -> None:
    rng = random.Random(2816)
    client = env.client
    headers = auth_headers()

    for index in range(25):
        mode = rng.choice(
            ["clean", "flex_zero", "date_range", "term", "seat", "fee_negative", "fee_float", "contract", "company_mismatch"]
        )
        start = TODAY + timedelta(days=rng.randint(-300, -30))
        end = start + timedelta(days=rng.randint(60, 700))
        tier = rng.choice(["standard", "premium", "strategic", "flex"])
        seats, fee = rng.choice([1, 2, 5]), rng.choice([0, 120_00, 500_000])
        company, contract, structural = COMPANY_A, rng.choice([None, CONTRACT_A_ACTIVE]), None

        if mode == "flex_zero":
            tier, seats = "flex", 0
        elif mode == "date_range":
            start, end = start + timedelta(days=30), start
        elif mode == "term":
            end = oracle.max_end_date(start) + timedelta(days=1)
        elif mode == "seat":
            tier, seats = "standard", 0
        elif mode == "fee_negative":
            fee = -5
        elif mode == "fee_float":
            fee, structural = 120_00 + 0.5, oracle.STRUCTURAL
        elif mode == "contract":
            contract = rng.choice([CONTRACT_A_TERMINATED, CONTRACT_B_ACTIVE, uuid.uuid4()])
        elif mode == "company_mismatch":
            company, contract = COMPANY_B, CONTRACT_A_ACTIVE

        payload = {
            "company_id": str(company),
            "contract_id": str(contract) if contract else None,
            "tier": tier,
            "seat_count": seats,
            "annual_fee_fen": fee,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        expected_code = structural or oracle.expected_validation(
            tier=tier,
            seat_count=seats,
            annual_fee_fen=fee,
            start=start,
            end=end,
            company_id=str(company),
            contract_id=payload["contract_id"],
            contracts=CONTRACTS,
        )
        response = client.post("/api/crm/memberships", json=payload, headers=headers)
        body = response.json()
        if expected_code is None:
            assert response.status_code == 201, (index, mode, body)
            assert body["status"] == oracle.expected_status(start, end, TODAY), (index, mode, body["status"])
            action = rng.choice(["suspend", "resume", "terminate"])
            reason = rng.choice(["合同到期", None])
            expected_http, expected_action_code, expected_status = oracle.expected_action(
                status=body["status"], action=action, reason=reason, start=start, end=end, today=TODAY
            )
            acted = client.post(
                f"/api/crm/memberships/{body['id']}/status",
                json={"action": action, "reason": reason},
                headers=headers,
            )
            assert acted.status_code == expected_http, (index, mode, action, acted.json())
            if expected_http == 200:
                assert acted.json()["status"] == expected_status
            else:
                assert acted.json()["code"] == expected_action_code
                if expected_http == 409:
                    assert acted.json()["details"]["allowed_actions"] == oracle.expected_allowed(body["status"])
        else:
            assert response.status_code == 422, (index, mode, body)
            assert body["code"] == expected_code, (index, mode, body)
