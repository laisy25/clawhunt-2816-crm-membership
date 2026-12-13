"""统一错误模型：所有业务失败都返回稳定的 code，便于前端与集成方分支处理。"""

from __future__ import annotations

from typing import Any

INVALID_ACTION = "CRM_MEMBERSHIP_INVALID_ACTION"
CONTRACT_MISMATCH = "CRM_MEMBERSHIP_CONTRACT_MISMATCH"


class ApiError(Exception):
    """带 HTTP 状态码与业务错误码的异常。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}
        self.errors = errors

    def to_payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            body["details"] = self.details
        if self.errors is not None:
            body["errors"] = self.errors
        return body


def unauthenticated() -> ApiError:
    return ApiError(401, "CRM_UNAUTHENTICATED", "缺少登录上下文或身份头非法")


def permission_denied(permission: str) -> ApiError:
    return ApiError(
        403,
        "CRM_PERMISSION_DENIED",
        f"缺少权限码 {permission}",
        details={"required_permission": permission},
    )


def membership_not_found(membership_id: Any) -> ApiError:
    # 其他 org 的会籍与已软删除记录统一 404，不泄露存在性。
    return ApiError(404, "CRM_MEMBERSHIP_NOT_FOUND", "会籍不存在", details={"membership_id": str(membership_id)})


def company_not_found(company_id: Any) -> ApiError:
    return ApiError(
        404,
        "CRM_COMPANY_NOT_FOUND",
        "企业不存在或不属于当前组织",
        details={"company_id": str(company_id)},
    )


def date_range_invalid(start_date: Any, end_date: Any) -> ApiError:
    return ApiError(
        422,
        "CRM_MEMBERSHIP_DATE_RANGE",
        "start_date 不能晚于 end_date",
        details={"start_date": str(start_date), "end_date": str(end_date)},
    )


def term_out_of_range(term_days: int, start_date: Any, end_date: Any) -> ApiError:
    return ApiError(
        422,
        "CRM_MEMBERSHIP_TERM_RANGE",
        "会籍期限必须在 1 天至 60 个月之间",
        details={"term_days": term_days, "start_date": str(start_date), "end_date": str(end_date)},
    )


def seat_count_invalid(tier: Any, seat_count: Any, *, reason: str | None = None) -> ApiError:
    details: dict[str, Any] = {"tier": str(getattr(tier, "value", tier)), "seat_count": seat_count}
    if reason is not None:
        details["reason"] = reason
    return ApiError(
        422,
        "CRM_MEMBERSHIP_SEAT_COUNT",
        "该档位下 seat_count 不合法：standard/premium/strategic 至少 1，flex 允许 0",
        details=details,
    )


def fee_invalid(annual_fee_fen: Any, *, reason: str | None = None) -> ApiError:
    details: dict[str, Any] = {"annual_fee_fen": annual_fee_fen}
    if reason is not None:
        details["reason"] = reason
    return ApiError(
        422,
        "CRM_MEMBERSHIP_FEE_INVALID",
        "annual_fee_fen 必须是非负整数（单位：分）",
        details=details,
    )


def contract_mismatch(contract_id: Any, reason: str, *, contract_status: Any = None, company_id: Any = None) -> ApiError:
    details: dict[str, Any] = {"contract_id": str(contract_id), "reason": reason}
    if contract_status is not None:
        details["contract_status"] = str(getattr(contract_status, "value", contract_status))
    if company_id is not None:
        details["contract_company_id"] = str(company_id)
    return ApiError(
        422,
        CONTRACT_MISMATCH,
        "contract_id 必须指向同一企业、且 status 为 draft 或 active 的合同",
        details=details,
    )


def invalid_action(current_status: Any, allowed: list[str]) -> ApiError:
    return ApiError(
        409,
        INVALID_ACTION,
        "当前状态不允许该操作",
        details={
            "current_status": str(getattr(current_status, "value", current_status)),
            "allowed_actions": allowed,
        },
    )


def reason_required(action: str) -> ApiError:
    return ApiError(
        422,
        "CRM_MEMBERSHIP_REASON_REQUIRED",
        f"{action} 操作必须填写 reason",
        details={"action": action, "field": "reason"},
    )


def reason_invalid(action: str, *, reason: str = "nul_character") -> ApiError:
    """reason 里带 NUL：PostgreSQL 的 text 类型无法存储 \\x00（SQLite 可以），
    必须在应用层统一拒绝，避免同一请求在测试库成功、在生产库 422。"""

    return ApiError(
        422,
        "CRM_MEMBERSHIP_REASON_INVALID",
        "reason 不能包含 NUL 字符",
        details={"action": action, "field": "reason", "reason": reason},
    )


# ---------------------------------------------------------------------------
# 框架层错误的统一信封
#
# 工单要求「所有失败都走统一 JSON 信封」。Starlette 默认的 404/405 是
# {"detail": "Not Found"}，未捕获异常是纯文本 "Internal Server Error"，
# 二者都会让前端/集成方拿到与业务错误不同的结构，因此在 app 层统一改写。
# ---------------------------------------------------------------------------

HTTP_STATUS_CODES: dict[int, tuple[str, str]] = {
    400: ("CRM_HTTP_BAD_REQUEST", "请求不合法"),
    401: ("CRM_HTTP_UNAUTHORIZED", "未认证"),
    403: ("CRM_HTTP_FORBIDDEN", "无权访问"),
    404: ("CRM_HTTP_NOT_FOUND", "资源或接口不存在"),
    405: ("CRM_HTTP_METHOD_NOT_ALLOWED", "该路径不支持此 HTTP 方法"),
    406: ("CRM_HTTP_NOT_ACCEPTABLE", "无法返回客户端要求的格式"),
    409: ("CRM_HTTP_CONFLICT", "请求与当前资源状态冲突"),
    413: ("CRM_HTTP_PAYLOAD_TOO_LARGE", "请求体过大"),
    415: ("CRM_HTTP_UNSUPPORTED_MEDIA_TYPE", "不支持的 Content-Type"),
    422: ("CRM_HTTP_UNPROCESSABLE_ENTITY", "请求无法处理"),
    429: ("CRM_HTTP_TOO_MANY_REQUESTS", "请求过于频繁"),
    500: ("CRM_INTERNAL_ERROR", "服务内部错误，请稍后重试"),
    503: ("CRM_HTTP_UNAVAILABLE", "服务暂不可用"),
}


def http_status_error(status: int, *, path: str | None = None, method: str | None = None) -> ApiError:
    """把框架层的 HTTP 错误（404 / 405 / 413 …）改写成统一信封。"""

    code, message = HTTP_STATUS_CODES.get(status, (f"CRM_HTTP_{status}", "请求失败"))
    details: dict[str, Any] = {}
    if method:
        details["method"] = method
    if path:
        details["path"] = path
    return ApiError(status, code, message, details=details)


def internal_error() -> ApiError:
    """兜底：任何未预期异常都回这个信封，绝不把堆栈或纯文本漏给调用方。"""

    return ApiError(500, "CRM_INTERNAL_ERROR", "服务内部错误，请稍后重试")


def constraint_violation(constraint: str | None = None) -> ApiError:
    """库层约束被触发（理论上应用层已挡住，作为最后一道防线回 422 而不是 500）。"""

    return ApiError(
        422,
        "CRM_MEMBERSHIP_CONSTRAINT_VIOLATION",
        "数据不满足库层约束",
        details={"constraint": constraint} if constraint else {},
    )


__all__ = [
    "CONTRACT_MISMATCH",
    "HTTP_STATUS_CODES",
    "INVALID_ACTION",
    "ApiError",
    "company_not_found",
    "constraint_violation",
    "contract_mismatch",
    "date_range_invalid",
    "fee_invalid",
    "http_status_error",
    "internal_error",
    "invalid_action",
    "membership_not_found",
    "permission_denied",
    "reason_invalid",
    "reason_required",
    "seat_count_invalid",
    "term_out_of_range",
    "unauthenticated",
]
