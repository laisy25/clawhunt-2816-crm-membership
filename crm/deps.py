"""FastAPI 依赖：身份上下文、权限、数据库会话、业务「今天」。

IAM 尚未就绪（S2-IAM），这里用「网关注入身份头」的桩依赖：
  X-User-Id / X-Org-Id / X-Site-Id / X-Permissions
生产替换点只有 get_principal 一个函数：改为校验 IAM 签发的 access token，
其余权限依赖与 service 都不用动。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date
from typing import Annotated

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from crm.errors import permission_denied, unauthenticated


class Principal(BaseModel):
    """当前请求主体（组织来自登录上下文，不接受客户端自报 org）。"""

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    permissions: frozenset[str] = frozenset()

    def has(self, permission: str) -> bool:
        return permission in self.permissions


def _parse_uuid(raw: str | None) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def get_principal(request: Request) -> Principal:
    """从网关注入的身份头构造主体；缺失或非法一律 401。"""

    user_id = _parse_uuid(request.headers.get("X-User-Id"))
    org_id = _parse_uuid(request.headers.get("X-Org-Id"))
    if user_id is None or org_id is None:
        raise unauthenticated()

    raw_permissions = request.headers.get("X-Permissions", "")
    permissions = frozenset(item.strip() for item in raw_permissions.split(",") if item.strip())
    return Principal(
        user_id=user_id,
        org_id=org_id,
        site_id=_parse_uuid(request.headers.get("X-Site-Id")),
        permissions=permissions,
    )


def require_permission(permission: str):
    """权限码依赖工厂：缺权限返回 403 CRM_PERMISSION_DENIED。"""

    def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if not principal.has(permission):
            raise permission_denied(permission)
        return principal

    return dependency


def get_session(request: Request) -> Iterator[Session]:
    """每请求一个 Session；失败统一回滚，避免半提交。"""

    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def get_today(request: Request) -> date:
    """业务「今天」，测试注入固定日期；批量刷新与接口共用同一口径。"""

    provider = getattr(request.app.state, "today_provider", None)
    if provider is None:  # pragma: no cover - 防御性分支
        from crm.clock import today_utc

        return today_utc()
    return provider()


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
DbSession = Annotated[Session, Depends(get_session)]
Today = Annotated[date, Depends(get_today)]


__all__ = [
    "CurrentPrincipal",
    "DbSession",
    "Principal",
    "Today",
    "get_principal",
    "get_session",
    "get_today",
    "require_permission",
]
