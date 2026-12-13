"""人工状态操作接口：suspend / resume / terminate 与 409 的 allowed_actions（验收 2、3）。"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from crm.models import MembershipStatus
from crm.domain.status import allowed_actions_for
from tests.conftest import (
    ORG,
    TODAY,
    auth_headers,
    create_membership,
    seed_membership,
)

D = date
COMPANY_A = "dddddddd-0000-4000-8000-00000000000a"


def action(env, membership_id, payload, *, headers=None):
    return env.client.post(
        f"/api/crm/memberships/{membership_id}/status",
        json=payload,
        headers=headers or auth_headers(),
    )


def logs_of(env, membership_id):
    response = env.client.get(
        f"/api/crm/memberships/{membership_id}/status-logs", headers=auth_headers()
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---------- 验收 2：suspend 后 resume 按当天日期重新派生 ----------


def test_suspend_then_resume_rederives_status_by_today(env):
    membership = create_membership(env)  # 2026-01-01 ~ 2026-12-31，今天 2026-06-15
    assert membership["status"] == "active"
    mid = membership["id"]

    suspended = action(env, mid, {"action": "suspend", "reason": "会员企业欠费核查"})
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["status"] == "suspended"
    assert suspended.json()["suspended_at"].startswith("2026-06-15")
    assert env.membership(uuid.UUID(mid)).status is MembershipStatus.suspended

    # 把「今天」拨到 end 前 11 天：恢复后必须重新派生成 expiring，而不是回到 active
    env.set_today(D(2026, 12, 20))
    resumed = action(env, mid, {"action": "resume", "reason": "欠费已补缴"})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "expiring"
    assert resumed.json()["suspended_at"] is None
    assert env.membership(uuid.UUID(mid)).status is MembershipStatus.expiring

    # 再挂起、把今天拨到结束之后恢复：应派生成 expired
    assert action(env, mid, {"action": "suspend", "reason": "合同复核"}).status_code == 200
    env.set_today(D(2027, 1, 5))
    expired = action(env, mid, {"action": "resume", "reason": "复核完成"})
    assert expired.status_code == 200, expired.text
    assert expired.json()["status"] == "expired"

    events = logs_of(env, mid)
    assert [(e["action"], e["from_status"], e["to_status"]) for e in events] == [
        ("suspend", "active", "suspended"),
        ("resume", "suspended", "expiring"),
        ("suspend", "expiring", "suspended"),
        ("resume", "suspended", "expired"),
    ]


def test_resume_from_active_is_conflict(env):
    membership = create_membership(env)
    response = action(env, membership["id"], {"action": "resume"})
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_INVALID_ACTION"
    assert body["details"]["current_status"] == "active"
    assert body["details"]["allowed_actions"] == ["suspend", "terminate"]


# ---------- 验收 3：expired 会籍执行 terminate 返回 409 ----------


def test_terminate_expired_membership_returns_409(env):
    expired_id = seed_membership(
        env,
        MembershipStatus.expired,
        start_date=D(2025, 1, 1),
        end_date=D(2025, 12, 31),
    )
    response = action(env, expired_id, {"action": "terminate", "reason": "过期清理"})
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_INVALID_ACTION"
    assert body["details"] == {"current_status": "expired", "allowed_actions": []}
    # 不允许的操作不能改状态、不能写审计
    assert env.membership(expired_id).status is MembershipStatus.expired
    assert logs_of(env, expired_id) == []


@pytest.mark.parametrize(
    ("status", "expected_allowed"),
    [
        (MembershipStatus.pending, ["terminate"]),
        (MembershipStatus.active, ["suspend", "terminate"]),
        (MembershipStatus.expiring, ["suspend", "terminate"]),
        (MembershipStatus.suspended, ["resume", "terminate"]),
        (MembershipStatus.expired, []),
        (MembershipStatus.terminated, []),
    ],
)
def test_allowed_actions_per_status_in_409_details(env, status, expected_allowed):
    membership_id = seed_membership(env, status)
    forbidden = [item for item in ("suspend", "resume", "terminate") if item not in expected_allowed]
    for item in forbidden:
        response = action(env, membership_id, {"action": item, "reason": "尝试非法操作"})
        assert response.status_code == 409, (item, response.text)
        assert response.json()["details"]["allowed_actions"] == expected_allowed
        assert response.json()["details"]["current_status"] == status.value
    assert allowed_actions_for(status) == expected_allowed


def test_terminate_on_suspended_is_conflict_after_termination(env):
    membership_id = seed_membership(env, MembershipStatus.suspended)
    first = action(env, membership_id, {"action": "terminate", "reason": "会员退会"})
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "terminated"

    second = action(env, membership_id, {"action": "terminate", "reason": "重复提交"})
    assert second.status_code == 409
    assert second.json()["details"] == {"current_status": "terminated", "allowed_actions": []}


# ---------- terminate 的入参与落库 ----------


def test_terminate_writes_terminated_at_and_reason(env):
    membership = create_membership(env)
    response = action(
        env,
        membership["id"],
        {"action": "terminate", "reason": "会员企业提前解约", "effective_date": "2026-06-20"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "terminated"
    assert body["terminated_at"].startswith("2026-06-20T00:00:00")
    assert body["terminate_reason"] == "会员企业提前解约"

    events = logs_of(env, membership["id"])
    assert len(events) == 1
    assert events[0]["action"] == "terminate"
    assert events[0]["from_status"] == "active"
    assert events[0]["to_status"] == "terminated"
    assert events[0]["reason"] == "会员企业提前解约"
    assert events[0]["effective_date"] == "2026-06-20"


def test_terminate_from_pending_and_expiring_allowed(env):
    pending_id = seed_membership(env, MembershipStatus.pending)
    assert action(env, pending_id, {"action": "terminate", "reason": "未生效即解约"}).json()["status"] == "terminated"
    expiring_id = seed_membership(env, MembershipStatus.expiring)
    assert action(env, expiring_id, {"action": "terminate", "reason": "到期不续"}).json()["status"] == "terminated"


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_terminate_requires_reason(env, reason):
    membership = create_membership(env)
    response = action(env, membership["id"], {"action": "terminate", "reason": reason})
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_REASON_REQUIRED"
    assert body["details"]["field"] == "reason"
    assert env.membership(uuid.UUID(membership["id"])).status is MembershipStatus.active


def test_unknown_action_is_rejected(env):
    membership = create_membership(env)
    response = action(env, membership["id"], {"action": "freeze", "reason": "未知动作"})
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_VALIDATION_ERROR"


def test_status_action_on_missing_membership_404(env):
    response = action(env, uuid.uuid4(), {"action": "suspend", "reason": "x"})
    assert response.status_code == 404
    assert response.json()["code"] == "CRM_MEMBERSHIP_NOT_FOUND"


def test_status_action_is_org_scoped(env):
    membership = create_membership(env)
    other_org_headers = auth_headers(org=uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002"))
    response = action(env, membership["id"], {"action": "suspend"}, headers=other_org_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "CRM_MEMBERSHIP_NOT_FOUND"


def test_suspend_reason_optional_and_defaults_to_today(env):
    membership = create_membership(env)
    response = action(env, membership["id"], {"action": "suspend"})
    assert response.status_code == 200, response.text
    assert response.json()["suspend_reason"] is None
    assert response.json()["suspended_at"].startswith(str(TODAY))


def test_long_suspend_reason_is_stored(env):
    """suspend_reason 与 terminate_reason 同为 Text：长备注在 SQLite 与 PG 上行为一致。

    原实现是 VARCHAR(500)，SQLite 不校验长度、PostgreSQL 会 422，属方言漂移；
    PG 侧复核见 review 报告。
    """

    membership = create_membership(env)
    reason = "欠费复核说明" * 200  # 1200 字符
    response = action(env, membership["id"], {"action": "suspend", "reason": reason})
    assert response.status_code == 200, response.text
    assert response.json()["suspend_reason"] == reason


@pytest.mark.parametrize("action_name", ["suspend", "terminate"])
def test_reason_with_nul_is_rejected_with_stable_code(env, action_name):
    """PostgreSQL 的 text 列不能存 NUL；应用层统一拒绝，避免 SQLite 200 / PG 422。"""

    membership = create_membership(env)
    response = action(env, membership["id"], {"action": action_name, "reason": "bad\x00nul"})
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "CRM_MEMBERSHIP_REASON_INVALID"
    assert body["details"] == {"action": action_name, "field": "reason", "reason": "nul_character"}
    assert env.membership(uuid.UUID(membership["id"])).status is MembershipStatus.active


def test_status_action_requires_status_permission(env):
    membership = create_membership(env)
    read_only = auth_headers(permissions=("crm.membership.read", "crm.membership.write"))
    response = action(env, membership["id"], {"action": "suspend"}, headers=read_only)
    assert response.status_code == 403
    assert response.json()["code"] == "CRM_PERMISSION_DENIED"
