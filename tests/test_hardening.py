"""鲁棒性 / 失败关闭 / 统一信封（S2-CRM-019 评审重点）。

这一组用例只关心三件事，与业务正常路径无关：

1. **任何输入都不许 500**：null 字段、超 BIGINT 整数、超长 header、日历两端日期、
   含 NUL 的查询串、畸形 JSON、错误 Content-Type。
2. **缺数据范围必须失败关闭**：没有 X-Org-Id（或非法）时，四个写/读接口都必须 401，
   绝不能默认放行某个 org。
3. **所有失败响应都是统一 JSON 信封**：`code` + `message` 字符串，框架层 404/405 也不例外，
   不允许出现 Starlette 默认的 `{"detail": ...}` 或纯文本 "Internal Server Error"。
"""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from crm.validation.membership import (
    MAX_FEE_FEN,
    MAX_SEAT_COUNT,
    add_months,
    term_bounds,
)
from tests.conftest import (
    COMPANY_A,
    COMPANY_B,
    CONTRACT_A_ACTIVE,
    TODAY,
    auth_headers,
    create_membership,
    membership_payload,
    seed_membership,
)
from crm.models import MembershipStatus

ENVELOPE_KEYS = {"code", "message"}


@pytest.fixture()
def raw(env):
    """不吞异常的普通客户端 + 一个不抛异常、看得到 500 响应的客户端。"""

    strict = TestClient(env.app, raise_server_exceptions=False)
    yield env, strict
    strict.close()


def _ok_envelope(response, expected_status: int) -> dict:
    """断言错误响应是可被前端口径消费的统一信封。"""

    assert response.status_code == expected_status, response.text
    body = response.json()
    assert isinstance(body, dict), body
    assert ENVELOPE_KEYS <= set(body), body
    assert isinstance(body["code"], str) and body["code"], body
    assert isinstance(body["message"], str) and body["message"], body
    assert "detail" not in body, "框架默认信封漏出来了：%r" % (body,)
    return body


# ---------------------------------------------------------------------------
# 1) 任何输入都不许 500
# ---------------------------------------------------------------------------


def test_unknown_path_returns_json_envelope(raw):
    env, strict = raw
    response = strict.get("/api/crm/definitely-not-here", headers=auth_headers())
    body = _ok_envelope(response, 404)
    assert body["code"] == "CRM_HTTP_NOT_FOUND"
    assert body["details"]["path"] == "/api/crm/definitely-not-here"


def test_wrong_method_returns_json_envelope_and_allow_header(raw):
    env, strict = raw
    mid = seed_membership(env, MembershipStatus.active)
    response = strict.request("DELETE", f"/api/crm/memberships/{mid}", headers=auth_headers())
    body = _ok_envelope(response, 405)
    assert body["code"] == "CRM_HTTP_METHOD_NOT_ALLOWED"
    assert "GET" in response.headers.get("allow", "") or "allow" in {k.lower() for k in response.headers}


def test_deep_path_with_nul_is_rejected_without_500(raw):
    env, strict = raw
    response = strict.get("/api/crm/memberships/%00%00", headers=auth_headers())
    _ok_envelope(response, 422)


@pytest.mark.parametrize(
    "query",
    ["?q=%00", "?q=%00%00&x=1", "?offset=999999999999999999999999", "?page=-1", "?%00=%00"],
)
def test_nul_and_garbage_query_string_never_500(raw, query):
    env, strict = raw
    mid = seed_membership(env, MembershipStatus.active)
    response = strict.get(f"/api/crm/memberships/{mid}{query}", headers=auth_headers())
    assert response.status_code < 500, response.text
    assert response.status_code in (200, 404, 422)


def test_malformed_json_body_is_422_envelope(raw):
    env, strict = raw
    response = strict.post(
        "/api/crm/memberships",
        content=b'{"tier": "standard", ',
        headers={**auth_headers(), "Content-Type": "application/json"},
    )
    _ok_envelope(response, 422)


@pytest.mark.parametrize("body", [[], "just-a-string", 42, None])
def test_non_object_json_body_is_422_envelope(raw, body):
    env, strict = raw
    response = strict.post(
        "/api/crm/memberships",
        content=json.dumps(body),
        headers={**auth_headers(), "Content-Type": "application/json"},
    )
    _ok_envelope(response, 422)


def test_wrong_content_type_is_not_500(raw):
    env, strict = raw
    response = strict.post(
        "/api/crm/memberships",
        content="tier=standard",
        headers={**auth_headers(), "Content-Type": "text/plain"},
    )
    assert response.status_code < 500, response.text


def test_overlong_header_is_not_500(raw):
    env, strict = raw
    mid = seed_membership(env, MembershipStatus.active)
    response = strict.get(
        f"/api/crm/memberships/{mid}",
        headers={"X-User-Id": "x" * 5000, "X-Org-Id": "y" * 5000, "X-Permissions": "z" * 20000},
    )
    assert response.status_code < 500, response.text
    _ok_envelope(response, 401)


@pytest.mark.parametrize(
    "overrides",
    [
        {"annual_fee_fen": MAX_FEE_FEN + 1},
        {"annual_fee_fen": 2**80},
        {"seat_count": MAX_SEAT_COUNT + 1},
        {"seat_count": 2**62},
        {"tier": None},
        {"seat_count": None},
        {"annual_fee_fen": None},
        {"start_date": None},
        {"end_date": None},
        {"start_date": "9999-12-31", "end_date": "0001-01-01"},
        {"contract_id": "not-a-uuid"},
    ],
)
def test_bad_scalars_are_422_not_500(raw, overrides):
    env, strict = raw
    payload = membership_payload(**overrides)
    response = strict.post("/api/crm/memberships", json=payload, headers=auth_headers())
    assert response.status_code < 500, response.text
    _ok_envelope(response, 422)


def test_over_bigint_fee_is_rejected_with_business_code(raw):
    env, strict = raw
    response = strict.post(
        "/api/crm/memberships",
        json=membership_payload(annual_fee_fen=MAX_FEE_FEN + 1),
        headers=auth_headers(),
    )
    body = _ok_envelope(response, 422)
    assert body["code"] == "CRM_MEMBERSHIP_FEE_INVALID"
    assert body["details"]["reason"] == "too_large"


def test_over_int_seat_count_is_rejected_with_business_code(raw):
    env, strict = raw
    response = strict.post(
        "/api/crm/memberships",
        json=membership_payload(seat_count=MAX_SEAT_COUNT + 1),
        headers=auth_headers(),
    )
    body = _ok_envelope(response, 422)
    assert body["code"] == "CRM_MEMBERSHIP_SEAT_COUNT"
    assert body["details"]["reason"] == "too_large"


@pytest.mark.parametrize(
    "payload_overrides",
    [
        {"start_date": "9999-12-01", "end_date": "9999-12-31"},
        {"start_date": "9999-12-31", "end_date": "9999-12-31"},
        {"start_date": "0001-01-01", "end_date": "0001-01-01"},
        {"start_date": "0001-01-01", "end_date": "0001-01-31"},
    ],
)
def test_calendar_edges_are_accepted_not_500(raw, payload_overrides):
    """日历两端：60 个月窗口越界不能抛 OverflowError，短期限应当正常保存。"""

    env, strict = raw
    response = strict.post(
        "/api/crm/memberships", json=membership_payload(**payload_overrides), headers=auth_headers()
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["start_date"] == payload_overrides["start_date"]
    assert created["end_date"] == payload_overrides["end_date"]
    # 0001 年的会籍相对 today=2026 已过期，9999 年的还没开始；两者都只要求不 500。
    assert created["status"] == ("pending" if created["start_date"] > "2026-06-15" else "expired")


def test_calendar_edge_patch_rederives_without_overflow(raw):
    env, strict = raw
    body = create_membership(env)
    response = strict.patch(
        f"/api/crm/memberships/{body['id']}",
        json={"start_date": "9999-12-01", "end_date": "9999-12-31"},
        headers=auth_headers(),
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "pending"


def test_terminate_with_effective_date_at_calendar_max(raw):
    env, strict = raw
    mid = seed_membership(env, MembershipStatus.pending)
    response = strict.post(
        f"/api/crm/memberships/{mid}/status",
        json={"action": "terminate", "reason": "日历上界", "effective_date": "9999-12-31"},
        headers=auth_headers(),
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "terminated"
    assert response.json()["terminated_at"].startswith("9999-12-31T00:00:00")


def test_very_long_terminate_reason_is_stored(raw):
    env, strict = raw
    mid = seed_membership(env, MembershipStatus.active)
    reason = "业务复核" * 500  # 2000 字符
    response = strict.post(
        f"/api/crm/memberships/{mid}/status",
        json={"action": "terminate", "reason": reason},
        headers=auth_headers(),
    )
    assert response.status_code == 200, response.text
    assert response.json()["terminate_reason"] == reason


# ---------------------------------------------------------------------------
# 2) 缺数据范围 → 失败关闭
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["X-Org-Id", "X-User-Id", "both"])
def test_missing_identity_fails_closed_on_every_endpoint(env, missing):
    mid = seed_membership(env, MembershipStatus.active)

    headers = auth_headers()
    if missing == "both":
        headers.pop("X-User-Id")
        headers.pop("X-Org-Id")
    else:
        headers.pop(missing)

    calls = [
        ("get", f"/api/crm/memberships/{mid}", None),
        ("get", f"/api/crm/memberships/{mid}/status-logs", None),
        ("patch", f"/api/crm/memberships/{mid}", {"seat_count": 3}),
        ("post", f"/api/crm/memberships/{mid}/status", {"action": "suspend"}),
        ("post", "/api/crm/memberships", membership_payload()),
    ]
    for method, path, body in calls:
        response = getattr(env.client, method)(path, headers=headers, **({"json": body} if body else {}))
        body_json = _ok_envelope(response, 401)
        assert body_json["code"] == "CRM_UNAUTHENTICATED", (method, path, body_json)


@pytest.mark.parametrize("header", ["X-Org-Id", "X-User-Id"])
@pytest.mark.parametrize("value", ["", "not-a-uuid", "0000", " ", "null"])
def test_invalid_identity_header_fails_closed(env, header, value):
    mid = seed_membership(env, MembershipStatus.active)
    headers = auth_headers()
    headers[header] = value
    response = env.client.get(f"/api/crm/memberships/{mid}", headers=headers)
    _ok_envelope(response, 401)


def test_org_header_does_not_let_client_pick_another_tenant(env):
    """org 只认登录上下文：拿别人的 org 头读本 org 记录必须 404。"""

    mid = seed_membership(env, MembershipStatus.active)
    response = env.client.get(f"/api/crm/memberships/{mid}", headers=auth_headers(org=env.ids["other_org"]))
    _ok_envelope(response, 404)


# ---------------------------------------------------------------------------
# 3) 统一信封 + UTC 时间戳
# ---------------------------------------------------------------------------


def test_success_timestamps_are_utc_z(env):
    body = create_membership(env)
    for field in ("created_at", "updated_at", "status_changed_at"):
        value = body[field]
        assert value.endswith("Z"), (field, value)
        assert "+00:00" not in value, (field, value)

    # terminated_at 由人工操作写入，同样必须是 UTC Z。
    mid = seed_membership(env, MembershipStatus.pending)
    response = env.client.post(
        f"/api/crm/memberships/{mid}/status",
        json={"action": "terminate", "reason": "到期清算"},
        headers=auth_headers(),
    )
    assert response.json()["terminated_at"].endswith("Z")


def test_all_business_errors_carry_stable_codes(env):
    """抽查四条业务错误路径：code 稳定、HTTP 码符合工单、details 可分支。"""

    # 409：expired 不允许任何动作
    expired = seed_membership(env, MembershipStatus.expired)
    conflict = env.client.post(
        f"/api/crm/memberships/{expired}/status", json={"action": "terminate", "reason": "x"}, headers=auth_headers()
    )
    body = _ok_envelope(conflict, 409)
    assert body["code"] == "CRM_MEMBERSHIP_INVALID_ACTION"
    assert body["details"]["allowed_actions"] == []

    # 422：合同不属于同一企业
    mismatch = env.client.post(
        "/api/crm/memberships",
        json=membership_payload(company_id=str(COMPANY_B), contract_id=str(CONTRACT_A_ACTIVE)),
        headers=auth_headers(),
    )
    assert _ok_envelope(mismatch, 422)["code"] == "CRM_MEMBERSHIP_CONTRACT_MISMATCH"

    # 404：跨租户与不存在同一口径
    assert _ok_envelope(env.client.get(f"/api/crm/memberships/{uuid.uuid4()}", headers=auth_headers()), 404)[
        "code"
    ] == "CRM_MEMBERSHIP_NOT_FOUND"

    # 422：terminate 缺 reason
    pending = seed_membership(env, MembershipStatus.pending)
    assert _ok_envelope(
        env.client.post(f"/api/crm/memberships/{pending}/status", json={"action": "terminate"}, headers=auth_headers()),
        422,
    )["code"] == "CRM_MEMBERSHIP_REASON_REQUIRED"


# ---------------------------------------------------------------------------
# 4) 纯函数边界：不依赖数据库也要挡住日历溢出
# ---------------------------------------------------------------------------


def test_term_bounds_at_calendar_max_is_clamped_not_overflowed():
    assert term_bounds(date.max) == (date.max, date.max)
    # 9999-12-01 距离日历末日不足 60 个月，窗口钳到 date.max。
    assert term_bounds(date(9999, 12, 1)) == (date(9999, 12, 1), date.max)


def test_add_months_raises_on_overflow_instead_of_wrapping():
    with pytest.raises(ValueError):
        add_months(date.max, 60)
    with pytest.raises(ValueError):
        add_months(date.min, -1)


def test_derive_handles_calendar_edges():
    """派生函数在 date.min / date.max 上也不许抛异常。"""

    from crm.domain.status import derive_status_from_dates
    from crm.models import MembershipStatus as S

    assert derive_status_from_dates(date.min, date.max, date.min, 30) is S.active
    assert derive_status_from_dates(date.min, date.max, date.max, 30) is S.expiring
    assert derive_status_from_dates(date.max, date.max, TODAY, 30) is S.pending


def test_term_bounds_respect_inclusive_dates():
    """边界语义：start_date / end_date 都是闭区间端点，同一天 = 1 天期限。"""

    start = date(2026, 3, 1)
    assert term_bounds(start) == (start, date(2031, 2, 28))


def test_half_open_conversion_avoids_double_counting_boundary_day():
    """闭区间换算成左闭右开后，相邻会籍的重叠判定就是一次简单比较：

    前一段占用到 3/30，后一段从 3/31 开始；闭区间下要写 ``prev.end < next.start``，
    换算成 [start, end+1) 后统一写成 ``prev.end <= next.start``，不会把边界日
    重复计入，也避免差一天的 off-by-one。
    """

    from crm.validation.membership import to_half_open

    first = to_half_open(date(2026, 3, 1), date(2026, 3, 30))
    second = to_half_open(date(2026, 3, 31), date(2026, 4, 30))
    assert first == (date(2026, 3, 1), date(2026, 3, 31))
    assert second == (date(2026, 3, 31), date(2026, 5, 1))
    # 左闭右开下两者正好相接、不重叠。
    assert first[1] <= second[0]
    # 日历上界无法表示开区间，退化为 date.max。
    assert to_half_open(date(9999, 12, 1), date.max) == (date(9999, 12, 1), date.max)


# ---------------------------------------------------------------------------
# 5) 兜底信封：未预期异常与库层约束也不许裸奔
# ---------------------------------------------------------------------------


def test_unhandled_exception_returns_json_500_envelope(env, monkeypatch):
    from crm.api import memberships as api_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("unexpected boom")

    monkeypatch.setattr(api_module.membership_service, "get_membership", boom)
    strict = TestClient(env.app, raise_server_exceptions=False)
    try:
        response = strict.get(f"/api/crm/memberships/{uuid.uuid4()}", headers=auth_headers())
    finally:
        strict.close()
    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "CRM_INTERNAL_ERROR"
    assert "Traceback" not in response.text


def test_database_constraint_violation_is_422_not_500(env, monkeypatch):
    """应用层漏掉的库层约束（作为最后防线）也要回 422 信封。"""

    from sqlalchemy.exc import IntegrityError

    from crm.services import membership_service as service_module

    def boom(*_args, **_kwargs):
        raise IntegrityError("INSERT ...", {}, Exception("CHECK constraint failed: membership_tier"))

    monkeypatch.setattr(service_module, "create_membership", boom)
    strict = TestClient(env.app, raise_server_exceptions=False)
    try:
        response = strict.post("/api/crm/memberships", json=membership_payload(), headers=auth_headers())
    finally:
        strict.close()
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "CRM_MEMBERSHIP_CONSTRAINT_VIOLATION"

