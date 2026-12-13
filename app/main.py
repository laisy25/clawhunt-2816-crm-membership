"""FastAPI 应用入口（S2-CRM-019 会籍日期与档位校验、状态派生、人工状态操作）。

本地运行：
    mkdir -p var
    CRM_DATABASE_URL=sqlite:///./var/local.db \\
    CRM_AUTO_CREATE_SCHEMA=true \\
    uvicorn app.main:create_app --factory --port 8000
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, IntegrityError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from crm.api.memberships import router as memberships_router
from crm.config import ConfigError, Settings
from crm.db import Base, build_engine, build_session_factory
from crm.errors import ApiError, constraint_violation, http_status_error, internal_error

logger = logging.getLogger("crm.http")


def _validation_body(exc: RequestValidationError) -> dict[str, Any]:
    errors = []
    for item in exc.errors():
        loc = [str(part) for part in item.get("loc", ()) if part != "body"]
        errors.append(
            {
                "loc": ".".join(loc) or "body",
                "message": item.get("msg", "invalid"),
                "type": item.get("type", "value_error"),
            }
        )
    return {"code": "CRM_VALIDATION_ERROR", "message": "请求参数校验失败", "errors": errors}


def _constraint_name(exc: Exception) -> str | None:
    """从驱动异常里尽量取出约束名（PG 有 diag，SQLite 的文案里带约束名）。"""

    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    if name:
        return str(name)
    text = str(orig or exc)
    for marker in ("constraint", "CHECK"):
        if marker in text:
            return text[:200]
    return None



def default_today() -> date:
    """业务「今天」：统一取 UTC 日期，批量刷新与接口共用同一口径。"""

    return datetime.now(timezone.utc).date()


def create_app(
    *,
    settings: Settings | None = None,
    database_url: str | None = None,
    session_factory: Any = None,
    today_provider: Callable[[], date] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="会员空间平台 · CRM 会籍", version="1.0.0")
    app.state.settings = settings
    app.state.today_provider = today_provider or default_today

    if session_factory is None:
        engine = build_engine(database_url or settings.database_url)
        app.state.engine = engine
        app.state.session_factory = build_session_factory(engine)
    else:
        app.state.engine = None
        app.state.session_factory = session_factory

    if settings.auto_create_schema and app.state.engine is not None:
        Base.metadata.create_all(app.state.engine)

    @app.exception_handler(ApiError)
    async def _api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=exc.to_payload())

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """404 / 405 等框架层错误也走统一信封，不返回 Starlette 的 {"detail": ...}。"""

        payload = http_status_error(
            exc.status_code, path=request.url.path, method=request.method
        ).to_payload()
        # 保留框架语义头（如 405 的 Allow）。
        headers = getattr(exc, "headers", None) or None
        return JSONResponse(status_code=exc.status_code, content=payload, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content=_validation_body(exc))

    @app.exception_handler(ConfigError)
    async def _config_error_handler(_request: Request, exc: ConfigError) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"code": "CRM_CONFIG_INVALID", "message": str(exc)},
        )

    @app.exception_handler(IntegrityError)
    async def _integrity_handler(_request: Request, exc: IntegrityError) -> JSONResponse:
        # 最后一道防线：应用层校验漏掉时，库层约束也不能变成 500。
        logger.warning("integrity error: %s", exc)
        return JSONResponse(status_code=422, content=constraint_violation(_constraint_name(exc)).to_payload())

    @app.exception_handler(DataError)
    async def _data_error_handler(_request: Request, exc: DataError) -> JSONResponse:
        logger.warning("data error: %s", exc)
        return JSONResponse(status_code=422, content=constraint_violation(_constraint_name(exc)).to_payload())

    @app.exception_handler(OperationalError)
    async def _operational_handler(_request: Request, exc: OperationalError) -> JSONResponse:
        logger.error("database unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"code": "CRM_DATABASE_UNAVAILABLE", "message": "数据库暂不可用，请稍后重试"},
        )

    @app.exception_handler(Exception)
    async def _unhandled_handler(_request: Request, exc: Exception) -> JSONResponse:
        """兜底：未预期异常也只回 JSON 信封，不把堆栈或纯文本漏出去。"""

        logger.exception("unhandled error: %s", exc)
        return JSONResponse(status_code=500, content=internal_error().to_payload())

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(memberships_router)
    return app


__all__ = ["create_app", "default_today"]
