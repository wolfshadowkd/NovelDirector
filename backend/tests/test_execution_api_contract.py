"""执行层 API 契约测试（v4.0 收尾）。

这些端点没有完整业务流测试（要跑通得先造项目 + 蓝图 + 章节），但它们的**契约**
是前端唯一的依靠：错误码、请求字段、放行入口。契约一旦被顺手改掉，前端会静默
降级成"点按钮没反应"。这里用最小成本把它们钉住。
"""

from __future__ import annotations

import pytest

from app.core.errors import (
    BeatRepeated,
    ConflictGateFailed,
    IdempotencyMismatch,
    error_body,
)
from app.schemas.execution_v3 import (
    ChapterExecutionContextView,
    ChapterReviewOutputV3,
    SelectAndRenderTurnRequest,
)


def _paths() -> dict[str, set[str]]:
    """从 OpenAPI 取路由表。

    不能遍历 `app.routes`：本项目的 router 是以 `_IncludedRouter` 挂载的，
    `route.path` 是空串，直接遍历会以为"端点不存在"。
    """
    from app.main import app

    spec = app.openapi()
    return {path: {m.lower() for m in ops} for path, ops in spec["paths"].items()}


@pytest.mark.parametrize(
    "method,path",
    [
        ("post", "/api/projects/{project_id}/chapters/{chapter_id}/execution/override-gate"),
        ("post", "/api/projects/{project_id}/chapters/{chapter_id}/pressure/regenerate"),
        ("post", "/api/projects/{project_id}/chapters/{chapter_id}/execution/finalize-gate"),
        # AI 一键精修：作者手动触发，不看 route
        ("post", "/api/projects/{project_id}/chapters/{chapter_id}/execution/refine"),
        ("post", "/api/projects/{project_id}/chapters/{chapter_id}/execution/select-and-render"),
    ],
)
def test_v4_endpoints_are_mounted(method, path):
    paths = _paths()
    assert path in paths, f"{method.upper()} {path} 不在路由表里"
    assert method in paths[path]


def test_select_and_render_accepts_optimistic_lock():
    req = SelectAndRenderTurnRequest(option_id="A", expected_state_version=3)
    assert req.expected_state_version == 3
    # 不传也合法：老前端不受影响
    assert SelectAndRenderTurnRequest(option_id="A").expected_state_version is None


def test_beat_repeated_is_a_409_with_actionable_details():
    exc = BeatRepeated(
        "重复了",
        turn_no=3,
        action="翻找冷柜",
        repeated_from_turn=1,
        remaining_option_ids=["B", "C"],
    )
    assert exc.http_status == 409
    body = error_body(exc)
    assert body["code"] == "BEAT_REPEATED"
    assert body["details"]["repeated_from_turn"] == 1
    assert body["details"]["remaining_option_ids"] == ["B", "C"]
    # 前端靠 retryable 决定是"换一个方案"还是"报错"
    assert body["details"]["retryable"] is True


def test_gate_failure_is_a_409_with_an_override_escape_hatch():
    exc = ConflictGateFailed(
        "未过闸",
        details={"route": "blueprint", "failed_checks": ["C1_hook"]},
    )
    assert exc.http_status == 409
    assert error_body(exc)["code"] == "GATE_FAILED"


def test_idempotency_mismatch_is_a_409():
    assert IdempotencyMismatch("stale").http_status == 409
    assert IdempotencyMismatch("stale").code == "IDEMPOTENCY_MISMATCH"


def test_review_overall_pass_is_serialized():
    """`overall_pass` 必须是真实字段。

    写成 `@property` 时 `model_dump()` 不含它，前端拿到的永远是 `undefined`，
    于是"通过"徽章永远不亮——这类静默失败最难查。
    """
    passed = ChapterReviewOutputV3(verdict="PASS")
    assert passed.model_dump()["overall_pass"] is True
    failed = ChapterReviewOutputV3(verdict="REWRITE")
    assert failed.model_dump()["overall_pass"] is False
    # 单一事实来源：显式传反了也会被 verdict 纠正
    assert ChapterReviewOutputV3(verdict="PASS", overall_pass=False).overall_pass is True


def test_execution_view_exposes_beats_and_state_version():
    fields = set(ChapterExecutionContextView.model_fields)
    assert {"beats", "state_version", "gate_detail", "current_hanzi"} <= fields
    # 「AI 一键精修」的结果必须能从视图读到，否则前端只能靠 toast 猜结果
    assert "refine_result" in fields
    statuses = ChapterExecutionContextView.model_fields["status"].annotation
    assert "needs_human" in str(statuses)
