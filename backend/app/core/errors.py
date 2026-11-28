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


class ConflictGateFailed(Conflict):
    """质量闸门没过（v4.0 P0-4）。

    409 而不是 422：请求本身没写错，是产物与质量契约冲突——前端该展示缺项清单
    并给出「重出 / 人工放行」两条路，而不是让作者改输入重试。

    `details` 必须带 `failed_checks` / `route` / `must_add` / `override_endpoint`：
    没有放行入口，`needs_human` 就是死胡同。
    """

    code = "GATE_FAILED"


class GateNotPassed(Conflict):
    """事后结算时才发现本章没有可结算的定稿版本。

    和 `ConflictGateFailed` 的区别：那个是"刚跑完闸门、产物不合格"（带 failed_checks，
    发生在终审那一刻）；这个是"闸门早就判死了，作者直接点「确认定稿并跨章」"
    ——闸门 REJECT 后草稿以 `is_current=false` 落库，结算找不到当前版本。

    以前这里复用 `Conflict("本章正文还没入库…")`，于是界面建议作者"去正文校审台
    重新渲染"——而正文明明在库里，只是没被置为定稿。错误建议比没提示更浪费时间。
    前端拿到这个码就直接弹人工放行，不再让作者自己去找入口。
    """

    code = "GATE_NOT_PASSED"


class BeatRepeated(Conflict):
    """本回合要演的这一拍，本章已经演过了（v4.0 P1-7）。

    409 而不是直接重渲染：重渲染一次 600~1000 字比让作者换一个方案贵得多，
    而且模型拿到同样的输入大概率再演一遍。`details` 带 `repeated_from_turn` /
    `action` / `remaining_option_ids`，前端据此高亮"换一个"。
    """

    code = "BEAT_REPEATED"

    def __init__(
        self,
        message: str,
        *,
        turn_no: int,
        action: str,
        repeated_from_turn: int | None = None,
        remaining_option_ids: list[str] | None = None,
    ) -> None:
        super().__init__(
            message,
            details={
                "turn_no": turn_no,
                "action": action,
                "repeated_from_turn": repeated_from_turn,
                "remaining_option_ids": remaining_option_ids or [],
                "retryable": True,
                "hint": "换一个方案；或把这一拍改成上一拍之后的新动作再提交。",
            },
        )
        self.turn_no = turn_no
        self.action = action



class RuleViolation(AppError):
    code = "RULE_VIOLATION"
    http_status = _HTTP_422


class StateDrift(AppError):
    code = "STATE_DRIFT"
    http_status = status.HTTP_500_INTERNAL_SERVER_ERROR


class TaskCancelled(BaseException):
    """作者主动终止了这次任务。

    499（nginx 的 client-closed-request）而不是 500：这不是故障，是作者的选择，
    前端要据此显示「已终止，可重新执行」，而不是弹一个红色报错。

    ## 为什么继承 BaseException 而不是 AppError

    继承 `Exception` 会被全项目 100 多处 `except Exception` 的兜底吞掉。
    实测踩过：`volume_plan` 的 `except Exception: response = None` 把取消当成了
    「模型调用失败」，于是走了确定性兜底，**返回 200 和一份编出来的卷结构**。
    作者以为停了，其实拿到一份假数据——比不取消更糟。

    让它继承 `BaseException`，所有 `except Exception` 自动放过它，取消能一路
    传到 `TaskContextMiddleware`，由那里统一转成 499 响应。这是唯一不需要在
    109 个兜底点逐个补 `except TaskCancelled: raise` 的做法，也不会漏掉以后新写的。
    """

    code = "TASK_CANCELLED"
    http_status = 499

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


def error_body(exc: AppError) -> dict[str, Any]:
    """M1 error envelope: `{"error": {"code", "message", "details"}}`."""
    return {"code": exc.code, "message": exc.message, "details": exc.details}
