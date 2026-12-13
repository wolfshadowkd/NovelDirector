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


def test_options_sent_to_the_browser_have_no_director_notes():
    """`director_notes` 是写给写手的，不能随响应发给作者。

    前端不渲染只是"看不见"，字段仍在 JSON 里，打开 devtools 就剧透了这一拍的
    认知差。所以视界用 `DirectorOptionView`：字段保留但序列化时剔除。
    """
    from app.schemas.execution_v3 import DirectorOptionView

    payload = {
        "option_id": "A",
        "strategy_type": "advance_main",
        "title": "摸黑找罐子",
        "scene_location": "灶房",
        "action_intent": "先摸黑摸索一圈，找到空罐",
        "stakes_and_risk": "被顾言看见窘态",
        "director_notes": {"information_gap": "她不知道罐子被换过", "tone_hint": "紧绷"},
    }
    dumped = DirectorOptionView.model_validate(payload).model_dump(mode="json")
    assert "director_notes" not in dumped
    # 写手要用的那份仍然完整（它走的是 DirectorOptionV3，不经视界）
    from app.schemas.execution_v3 import DirectorOptionV3

    assert DirectorOptionV3.model_validate(payload).director_notes.tone_hint == "紧绷"
    # 视界真的换成了这个子类，而不是只在测试里建了个模型
    from typing import get_args

    ann = ChapterExecutionContextView.model_fields["current_options"].annotation
    assert get_args(ann)[0] is DirectorOptionView


def test_view_accepts_option_instances_not_just_dicts():
    """视界是拿 `DirectorOptionV3` **实例**构造的，子类必须接得住。

    真实事故（2026-12-12）：`current_options` 改成 `DirectorOptionView` 之后，
    pydantic 只在"输入是同一个类"时直接放行，父类实例交给子类校验被判成
    `model_type` 错误——整页 500，作者只看到「加载推演上下文失败」。
    """
    from app.schemas.execution_v3 import DirectorOptionV3, DirectorOptionView

    opt = DirectorOptionV3(
        option_id="A",
        strategy_type="advance_main",
        title="摸黑找罐子",
        scene_location="灶房",
        action_intent="先摸黑摸索一圈",
        stakes_and_risk="被看见窘态",
        director_notes={"information_gap": "她不知道罐子被换过", "tone_hint": "紧绷"},
    )
    view = DirectorOptionView.model_validate(opt)
    assert view.action_intent == "先摸黑摸索一圈"
    assert "director_notes" not in view.model_dump(mode="json")


def test_legacy_options_still_render_after_the_split():
    """旧断点里的选项只有 `turn_beat_outline` / `risk_or_cost`。

    升级后重新打开那一章，不能因为字段改名就把三条路显示成空白——父类的
    `_coerce_legacy_option` 会把旧字段投影成轻意图，视界子类必须继承它。
    """
    from app.schemas.execution_v3 import DirectorOptionView

    legacy = {
        "option_id": "B",
        "strategy_type": "reversal",
        "title": "把罐子摔在地上",
        "scene_location": "灶房",
        "turn_beat_outline": ["抓起罐子掂了掂", "当着顾言的面摔下去"],
        "risk_or_cost": "彻底撕破脸",
    }
    opt = DirectorOptionView.model_validate(legacy)
    assert opt.action_intent == "抓起罐子掂了掂"
    assert opt.stakes_and_risk == "彻底撕破脸"


def test_execution_view_carries_character_display_names():
    """视界必须带「角色 id → 名字」。

    结算回执的 `character_reconciliations[].character_id`、物资变化的
    `owner_character_id`、认知获取的 `character_id` 都是结构层主键
    （`char_mengliu`），而 Bible 不在前端手上——没有这张表，界面只能显示主键。
    """
    from app.services.chapter_execution import _character_names

    class _Char:
        character_id = "char_mengliu"
        name = "孟骝"
        baseline_goal = "搜出能交差的东西"

    names = _character_names({"bible": {"characters": [_Char()]}})
    assert names == {"char_mengliu": "孟骝"}
    assert "character_names" in ChapterExecutionContextView.model_fields

    # 没名字的角色不进表：前端原样显示 id，不编名字
    class _Nameless:
        character_id = "char_x"
        name = ""
        baseline_goal = ""

    assert _character_names({"bible": {"characters": [_Nameless()]}}) == {}
