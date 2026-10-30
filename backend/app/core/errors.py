from __future__ import annotations

from typing import Any

from fastapi import status

# Starlette 1.x 起 `HTTP_422_UNPROCESSABLE_ENTITY` 被改名并标记弃用；这里做兼容
# 取值，避免导入期刷一条 deprecation warning，同时不绑定新版本。
_HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


class AppError(Exception):
    code = "APP_ERROR"
    http_status = status.HTTP_400_BAD_REQUEST

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(AppError):
    code = "NOT_FOUND"
    http_status = status.HTTP_404_NOT_FOUND


class Forbidden(AppError):
    code = "FORBIDDEN"
    http_status = status.HTTP_403_FORBIDDEN


class Conflict(AppError):
    code = "CONFLICT"
    http_status = status.HTTP_409_CONFLICT


class VersionConflict(AppError):
    code = "VERSION_CONFLICT"
    http_status = status.HTTP_409_CONFLICT


class IdempotencyMismatch(AppError):
    code = "IDEMPOTENCY_MISMATCH"
    http_status = status.HTTP_409_CONFLICT


class RerollBudgetExhausted(Conflict):
    """FR-DIR-06：重 roll 预算用尽。

    PRD 指定的业务错误码是 `4001`（「超限返回错误码 4001」），HTTP 语义仍是
    409（请求与当前预算状态冲突）。`details.scope` 区分章级/场级，前端据此
    决定提示文案。
    """

    code = "4001"


class HardValidationFailed(AppError):
    code = "HARD_VALIDATION_FAILED"
    http_status = _HTTP_422


class RuleViolation(AppError):
    code = "RULE_VIOLATION"
    http_status = _HTTP_422


class StateDrift(AppError):
    code = "STATE_DRIFT"
    http_status = status.HTTP_500_INTERNAL_SERVER_ERROR


def error_body(exc: AppError) -> dict[str, Any]:
    """M1 error envelope: `{"error": {"code", "message", "details"}}`."""
    return {"code": exc.code, "message": exc.message, "details": exc.details}
