"""运行期配置：全部来自环境变量，不落盘、不硬编码密钥。"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_DATABASE_URL = "postgresql+psycopg://crm_app@localhost:5432/member_space"
DEFAULT_EXPIRING_DAYS = 30
EXPIRING_DAYS_ENV = "CRM_MEMBERSHIP_EXPIRING_DAYS"
MAX_EXPIRING_DAYS = 365


class ConfigError(RuntimeError):
    """配置非法：进程启动即失败，避免带错误阈值跑批量刷新。"""


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def membership_expiring_days() -> int:
    """距离到期「不超过 N 天」的阈值，环境变量 CRM_MEMBERSHIP_EXPIRING_DAYS，默认 30。

    非法值直接抛 ConfigError（启动失败），不做静默回退——静默回退会让
    批量刷新与接口在阈值上分叉，是很难查的数据不一致。
    """

    raw = _env(EXPIRING_DAYS_ENV, str(DEFAULT_EXPIRING_DAYS)).strip()
    try:
        value = int(raw)
    except ValueError as exc:  # pragma: no cover - 防御性分支
        raise ConfigError(f"{EXPIRING_DAYS_ENV} 必须是整数，当前为 {raw!r}") from exc
    if not 1 <= value <= MAX_EXPIRING_DAYS:
        raise ConfigError(f"{EXPIRING_DAYS_ENV} 必须在 1–{MAX_EXPIRING_DAYS} 之间，当前为 {value}")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    iam_mode: str = "stub"
    expiring_days: int = DEFAULT_EXPIRING_DAYS
    auto_create_schema: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=_env("CRM_DATABASE_URL", DEFAULT_DATABASE_URL),
            redis_url=_env("CRM_REDIS_URL", "redis://localhost:6379/0"),
            iam_mode=_env("CRM_IAM_MODE", "stub"),
            expiring_days=membership_expiring_days(),
            auto_create_schema=_env("CRM_AUTO_CREATE_SCHEMA", "false").lower()
            in {"1", "true", "yes"},
        )


__all__ = [
    "DEFAULT_EXPIRING_DAYS",
    "EXPIRING_DAYS_ENV",
    "MAX_EXPIRING_DAYS",
    "ConfigError",
    "Settings",
    "membership_expiring_days",
]
