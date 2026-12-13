"""AI 一键精修：作者手动触发的「全文精修 + 复检」闭环。

与闸门自动闭环的区别只有一处，但这一处决定了它该不该存在：自动闭环在
`route=blueprint` 时把稿子直接退回上游（Editor 拿着正文补不出一场不存在的
戏），而作者点「一键精修」的语义是"先让 AI 在现有正文里把问题都补掉"。

这里锁四件事：

1. 精修**不看 route**，且提示词明确要求把缺的戏写出来（不是只改措辞）。
2. 精修没产出改动时，不许把原稿标成"已精修"，也不许白烧一次复检。
3. 复检没过 → 精修稿以 `gate_status='refined'` 落库（区别于机器判死的
   `rejected`），并如实列出"还差哪几条"。
4. 复检通过 → 写成 current 版本，但**不自动对账**：入库由作者确认。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import Conflict
from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.schemas.execution_v3 import ChapterReviewOutputV3, CheckItem
from app.services import chapter_execution as ce
from app.services.reviewer_v2 import run_chapter_editor

ALL_CHECKS = (
    "C1_hook",
    "C2_agency",
    "C3_event",
    "C4_mechanism",
    "C5_voice",
    "C6_repeat",
    "C7_prop",
    "C8_pov",
    "C9_leak",
)

PROSE = "林巡推开厨房门，冷柜发出空洞的回响。" * 120
REFINED = PROSE + "门外传来脚步，他把手电按灭。" * 20


def _blueprint() -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 空罐",
        chapter_goal="找到吃的",
        entry_premise="林巡在废弃厨房清点余粮",
        active_conflict_and_pressure="外面有搜捕队",
        target_word_count=2000,
        estimated_turns=3,
        involved_character_ids=["c1"],
        scene_affordances=[
SceneAffordance(affordance_id="wp_1", label="确认冷柜里还有什么"),
SceneAffordance(affordance_id="wp_2", label="找到能吃的东西"),
],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="怎么找、找的顺序",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="门外传来脚步"),
    )


def _review(*failed: str, verdict: str = "REWRITE", route: str = "editor"):
    checks = [
        CheckItem(
            check_id=cid,
            question=f"{cid} 的问题",
            passed=cid not in failed,
            evidence="" if cid not in failed else "正文里的原文片段",
            fix="" if cid not in failed else "补一场对峙",
        )
        for cid in ALL_CHECKS
    ]
    return ChapterReviewOutputV3(
        verdict=verdict,
        checks=checks,
        rewrite_brief={"must_add": ["补一场对峙"], "must_change": [], "must_cut": []},
        route=route,
    )


def _ctx(project_id: str, chapter_id: str, review, prose: str = PROSE) -> dict:
    return {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "chapter_no": 1,
        "blueprint": _blueprint(),
        "bible": {
            "characters": [{"name": "林巡", "role": "protagonist"}],
            "world": {"world_name": "末世据点"},
        },
        "contract": None,
        "runtime_state": None,
        "full_prose": prose,
        "prose_rendered": True,
        "review_result": review,
        "gate_detail": None,
        "editor_result": None,
        "refine_result": None,
        "status": "needs_human",
        "previous_chapter_tail": "",
        "current_chars": len(prose),
        "current_hanzi": 0,
    }


def _install(project_id: str, chapter_id: str, ctx: dict) -> None:
    ce._EXECUTION_STATE_CACHE[f"{project_id}:{chapter_id}"] = ctx


@pytest.fixture(autouse=True)
def _stub_length_plan(monkeypatch):
    """字数区间默认给一个「PROSE 正好落在里面」的计划。

    精修流程会读 `chapters/platform_profiles` 算区间；单元测试用的是 AsyncMock
    session，真去 fetch 会拿到 Mock 行。需要测字数行为的用例自己覆盖这个 stub。
    """
    monkeypatch.setattr(
        ce,
        "_length_plan_for",
        AsyncMock(
            return_value={
                "preset": "standard",
                "target_words": 2280,
                "range_min": 2000,
                "range_max": 2500,
            }
        ),
    )


def _drop(project_id: str, chapter_id: str) -> None:
    ce._EXECUTION_STATE_CACHE.pop(f"{project_id}:{chapter_id}", None)


@pytest.fixture(autouse=True)
def _stub_edit_mode(monkeypatch):
    """默认让定点模式"没有可用编辑"，走全文重写兜底。

    真实的 `run_chapter_editor_edits` 会打模型。老用例各自 mock 的是
    `run_chapter_editor`（兜底路径），所以这里默认把它挡掉，行为才和以前一致；
    要测定点模式的用例自己覆盖。
    """

    async def _no_edits(session, *, draft_text, **_kwargs):
        return draft_text, {
            "mode": "edits",
            "edits": [],
            "skipped": [],
            "errors": ["stub: 没有可用编辑"],
            "applied_checks": [],
        }

    monkeypatch.setattr(ce, "run_chapter_editor_edits", _no_edits)



# ---------------------------------------------------------------------------
# gate_detail → review 的可逆性（重启后精修入口不能消失）
# ---------------------------------------------------------------------------


def test_gate_detail_roundtrip_never_yields_pass():
    detail = ce._gate_detail(
        _review("C1_hook", "C7_prop", verdict="REJECT", route="blueprint")
    )

    restored = ce._review_from_gate_detail(detail)

    assert restored is not None
    assert restored.verdict == "REJECT"
    assert {c.check_id for c in restored.checks} == {"C1_hook", "C7_prop"}
    assert all(not c.passed for c in restored.checks)
    assert restored.rewrite_brief["must_add"] == ["补一场对峙"]
    # 三个清单都要能还原，否则重启后精修只会补事件
    assert set(restored.rewrite_brief) == {"must_add", "must_change", "must_cut"}


def test_gate_detail_without_failures_restores_nothing():
    assert ce._review_from_gate_detail({"verdict": "PASS", "failed_checks": []}) is None
    assert ce._review_from_gate_detail(None) is None


def test_contradictory_gate_detail_is_not_treated_as_pass():
    """落库写着 PASS 却带着未过项：以未过项为准，绝不还原成 PASS。"""
    restored = ce._review_from_gate_detail(
        {"verdict": "PASS", "failed_checks": [{"check_id": "C3_event", "fix": "补事件"}]}
    )
    assert restored is not None
    assert restored.verdict == "REWRITE"


# ---------------------------------------------------------------------------
# 编辑提示词：全量精修必须要求"把缺的戏写出来"
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_repair_prompt_demands_new_scenes_not_word_tweaks():
    gateway = AsyncMock(return_value=SimpleNamespace(content=REFINED))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_chapter_editor(
            session=AsyncMock(),
            draft_text=PROSE,
            review=_review("C3_event"),
            full_repair=True,
        )

    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "一键全文精修" in prompt
    assert "谁想要什么" in prompt, "必须要求写清事件四要素，而不是只改措辞"
    assert "只做加法" in prompt
    assert out == REFINED


@pytest.mark.asyncio
async def test_automatic_closed_loop_keeps_the_old_prompt():
    """自动闭环（full_repair=False）不该出现作者专属指令。"""
    gateway = AsyncMock(return_value=SimpleNamespace(content=REFINED))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        await run_chapter_editor(
            session=AsyncMock(),
            draft_text=PROSE,
            review=_review("C3_event"),
        )

    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "一键全文精修" not in prompt


# ---------------------------------------------------------------------------
# 完整流程
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refine_pass_writes_current_version_but_does_not_commit(monkeypatch):
    pid, cid = "p_refine_pass", "c_refine_pass"
    ctx = _ctx(pid, cid, _review("C3_event", "C5_voice", route="blueprint"))
    _install(pid, cid, ctx)
    written: dict = {}
    persisted: dict = {}

    async def fake_write(session, project_id, chapter_id, text, **kwargs):
        written.update(text=text, **kwargs)
        return True

    async def fake_persist_detail(session, chapter_id, review, cold=None):
        persisted.update(review=review, cold=cold)

    monkeypatch.setattr(ce, "run_chapter_editor", AsyncMock(return_value=REFINED))
    monkeypatch.setattr(
        ce, "run_reviewer_v3", AsyncMock(return_value=_review(verdict="PASS"))
    )
    monkeypatch.setattr(
        ce,
        "run_cold_reader",
        AsyncMock(return_value=SimpleNamespace(verdict="PASS")),
    )
    monkeypatch.setattr(ce, "_write_current_version", fake_write)
    monkeypatch.setattr(ce, "_persist_gate_detail", fake_persist_detail)
    monkeypatch.setattr(
        ce,
        "get_or_create_execution_context",
        AsyncMock(return_value="VIEW"),
    )
    try:
        out = await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    assert out == "VIEW"
    assert ctx["full_prose"] == REFINED
    assert ctx["status"] == "reviewed", "通过后停在待确认，不自动定稿"
    assert written["gate_status"] == "passed"
    assert written["text"] == REFINED
    # 通过的快照必须落库：否则重启后报告区会还原成精修前那份失败清单
    assert persisted["review"].verdict == "PASS"
    assert persisted["cold"].verdict == "PASS"
    assert ctx["refine_result"].changed is True
    assert ctx["refine_result"].verdict_after == "PASS"
    assert ctx["refine_result"].cold_verdict == "PASS"
    assert ctx["refine_result"].remaining_checks == []
    # 不自动对账：ctx 里不该出现 chapter_snapshot / reconciliation_result
    assert ctx.get("chapter_snapshot") is None
    assert ctx.get("reconciliation_result") is None


@pytest.mark.asyncio
async def test_refine_still_failing_saves_a_refined_draft_not_a_rejected_one(monkeypatch):
    pid, cid = "p_refine_fail", "c_refine_fail"
    ctx = _ctx(pid, cid, _review("C3_event"))
    _install(pid, cid, ctx)
    saved: dict = {}

    async def fake_save(session, project_id, chapter_id, text, review, ctx_, **kwargs):
        saved.update(text=text, review=review, **kwargs)
        return True

    monkeypatch.setattr(ce, "run_chapter_editor", AsyncMock(return_value=REFINED))
    monkeypatch.setattr(
        ce, "run_reviewer_v3", AsyncMock(return_value=_review("C3_event", "C6_repeat"))
    )
    monkeypatch.setattr(ce, "_save_rejected_draft", fake_save)
    monkeypatch.setattr(
        ce, "_write_current_version", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    assert ctx["status"] == "needs_human"
    assert saved["gate_status"] == "refined", "作者让 AI 改过的稿子不是机器判死的 rejected"
    assert saved["text"] == REFINED
    assert ctx["refine_result"].verdict_after == "REWRITE"
    assert set(ctx["refine_result"].remaining_checks) == {"C3_event", "C6_repeat"}
    assert ctx["refine_result"].rejected_draft_saved is True
    assert "2 项未过" in ctx["refine_result"].note


@pytest.mark.asyncio
async def test_refine_without_any_change_does_not_re_review(monkeypatch):
    """模型原样返回时：不标"已精修"，也不再花一次审查。"""
    pid, cid = "p_refine_noop", "c_refine_noop"
    ctx = _ctx(pid, cid, _review("C3_event"))
    _install(pid, cid, ctx)
    reviewer = AsyncMock()

    monkeypatch.setattr(ce, "run_chapter_editor", AsyncMock(return_value=PROSE))
    monkeypatch.setattr(ce, "run_reviewer_v3", reviewer)
    monkeypatch.setattr(
        ce, "_write_current_version", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    assert ctx["refine_result"].changed is False
    assert ctx["refine_result"].remaining_checks == ["C3_event"]
    assert reviewer.await_count == 0
    assert ctx["full_prose"] == PROSE


@pytest.mark.asyncio
async def test_refine_without_a_review_is_a_conflict(monkeypatch):
    pid, cid = "p_refine_none", "c_refine_none"
    ctx = _ctx(pid, cid, None)
    _install(pid, cid, ctx)
    try:
        with pytest.raises(Conflict):
            await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)


@pytest.mark.asyncio
async def test_concurrent_refine_is_rejected(monkeypatch):
    """双击 / 两个标签页同时点：第二次直接 409，不并发改同一份正文。"""
    pid, cid = "p_refine_busy", "c_refine_busy"
    ce._IN_FLIGHT_REFINES.add(f"{pid}:{cid}")
    try:
        with pytest.raises(Conflict):
            await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        ce._IN_FLIGHT_REFINES.discard(f"{pid}:{cid}")


@pytest.mark.asyncio
async def test_refine_review_failure_keeps_the_previous_report(monkeypatch):
    """复检本身没跑成（fail-closed 的 9 条全否）时，不能覆盖上一份有效报告。"""
    pid, cid = "p_refine_broken", "c_refine_broken"
    old_review = _review("C3_event")
    ctx = _ctx(pid, cid, old_review)
    _install(pid, cid, ctx)
    fail_closed = ChapterReviewOutputV3(
        verdict="REJECT",
        checks=[
            CheckItem(
                check_id=cid_,
                passed=False,
                evidence="（审查未完成：timeout）",
                fix="重试",
            )
            for cid_ in ALL_CHECKS
        ],
        route="blueprint",
    )

    monkeypatch.setattr(ce, "run_chapter_editor", AsyncMock(return_value=REFINED))
    monkeypatch.setattr(ce, "run_reviewer_v3", AsyncMock(return_value=fail_closed))
    monkeypatch.setattr(ce, "_save_rejected_draft", AsyncMock())
    monkeypatch.setattr(ce, "_write_current_version", AsyncMock(return_value=True))
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    assert ctx["review_result"] is old_review, "复检失败不该把报告改成 9 条全否"
    assert ctx["refine_result"].verdict_after == "REVIEW_FAILED"
    assert ctx["refine_result"].changed is True
    assert ctx["full_prose"] == REFINED, "精修改动要留下，作者还能看到全文"


# ---------------------------------------------------------------------------
# 定点改写：只改病灶那几句，其余逐字节保留
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refine_prefers_spot_edits_and_never_rewrites_the_whole_chapter(monkeypatch):
    """定点模式产出编辑时，不许再走全文重写——那是"病灶外被改"的唯一来源。"""
    pid, cid = "p_refine_edits", "c_refine_edits"
    ctx = _ctx(pid, cid, _review("C5_voice"))
    _install(pid, cid, ctx)

    edited = PROSE.replace("林巡推开厨房门", "林巡一把推开厨房门", 1)

    async def fake_edits(session, *, draft_text, **_kwargs):
        assert draft_text == PROSE
        return edited, {
            "mode": "edits",
            "edits": [
                {
                    "check_id": "C5_voice",
                    "op": "replace",
                    "anchor": "林巡推开厨房门",
                    "occurrence": "first",
                    "at": 0,
                }
            ],
            "skipped": [],
            "errors": [],
            "applied_checks": ["C5_voice"],
        }

    monkeypatch.setattr(ce, "run_chapter_editor_edits", fake_edits)
    monkeypatch.setattr(
        ce,
        "run_chapter_editor",
        AsyncMock(side_effect=AssertionError("定点模式成功时不该走全文重写")),
    )
    monkeypatch.setattr(ce, "run_reviewer_v3", AsyncMock(return_value=_review()))
    monkeypatch.setattr(
        ce, "run_cold_reader", AsyncMock(return_value=SimpleNamespace(verdict="PASS"))
    )
    monkeypatch.setattr(ce, "_write_current_version", AsyncMock(return_value=True))
    monkeypatch.setattr(ce, "_persist_gate_detail", AsyncMock())
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    assert ctx["full_prose"] == edited
    # 除了那一处锚点，其余 119 句一个字都没动
    assert ctx["full_prose"].count("林巡推开厨房门") == 119
    result = ctx["refine_result"]
    assert result.mode == "edits"
    assert len(result.edits_applied) == 1
    assert result.edits_applied[0]["check_id"] == "C5_voice"
    assert result.off_target == []
    assert result.guard == ""


@pytest.mark.asyncio
async def test_refine_guard_keeps_the_original_when_the_edit_drops_below_the_floor(monkeypatch):
    """日志实证：精修把 2033 字压到 1781、2042 压到 1920，跌破平台下限。

    护栏必须拦在**写回之前**：原稿保留、不标"已精修"、也不再白烧一次复检。
    """
    pid, cid = "p_refine_guard", "c_refine_guard"
    ctx = _ctx(pid, cid, _review("C6_repeat"))
    _install(pid, cid, ctx)
    reviewer = AsyncMock()

    async def shrinking(session, *, draft_text, **_kwargs):
        return PROSE[:1500], {
            "mode": "edits",
            "edits": [{"check_id": "C6_repeat", "op": "delete", "anchor": "x", "at": 0}],
            "skipped": [],
            "errors": [],
            "applied_checks": ["C6_repeat"],
        }

    monkeypatch.setattr(ce, "run_chapter_editor_edits", shrinking)
    monkeypatch.setattr(ce, "run_reviewer_v3", reviewer)
    monkeypatch.setattr(ce, "_write_current_version", AsyncMock(return_value=True))
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    result = ctx["refine_result"]
    assert ctx["full_prose"] == PROSE, "被护栏拦下的稿子绝不能写回"
    assert result.changed is False
    assert "下限" in result.guard
    assert reviewer.await_count == 0, "稿子没变，不该再花一次复检"
    assert result.after_words == result.before_words


@pytest.mark.asyncio
async def test_refine_guard_rejects_shrinking_while_it_should_be_expanding(monkeypatch):
    """已经低于下限的章节，精修还往下删 → 拦。"""
    pid, cid = "p_refine_guard2", "c_refine_guard2"
    short = PROSE[:1800]
    ctx = _ctx(pid, cid, _review("C6_repeat"), prose=short)
    _install(pid, cid, ctx)

    async def shrink(session, *, draft_text, **_kwargs):
        return draft_text[:1500], {
            "mode": "edits",
            "edits": [{"check_id": "C6_repeat", "op": "delete", "anchor": "x", "at": 0}],
            "skipped": [],
            "errors": [],
            "applied_checks": ["C6_repeat"],
        }

    monkeypatch.setattr(ce, "run_chapter_editor_edits", shrink)
    monkeypatch.setattr(ce, "run_reviewer_v3", AsyncMock())
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    assert ctx["full_prose"] == short
    assert "需要扩写时反而短了" in ctx["refine_result"].guard


@pytest.mark.asyncio
async def test_refine_falls_back_to_whole_text_and_reports_off_target_changes(monkeypatch):
    """模型交不出编辑清单时退回全文重写，但必须把"病灶外改动"算出来给作者看。"""
    pid, cid = "p_refine_fallback", "c_refine_fallback"
    ctx = _ctx(pid, cid, _review("C3_event"))
    _install(pid, cid, ctx)

    # 改了一句评审完全没提到的氛围句
    rewritten = PROSE.replace("冷柜发出空洞的回响", "冷柜发出沉闷的回响", 1)

    monkeypatch.setattr(ce, "run_chapter_editor", AsyncMock(return_value=rewritten))
    monkeypatch.setattr(ce, "run_reviewer_v3", AsyncMock(return_value=_review("C3_event")))
    monkeypatch.setattr(ce, "_save_rejected_draft", AsyncMock(return_value=True))
    monkeypatch.setattr(ce, "_write_current_version", AsyncMock(return_value=True))
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    result = ctx["refine_result"]
    assert result.mode == "whole_text"
    assert result.edits_applied == []
    assert result.off_target, "病灶外的改动必须被列出来，不能悄悄发生"
    # off_target 列的是**原稿里**被改掉、又没有任何检查项指向的句子
    assert any("冷柜发出空洞的回响" in s for s in result.off_target)


# ---------------------------------------------------------------------------
# 未过闸草稿落库：真实函数（不许 monkeypatch 掉）
#
# 2026-12-13 第 1 章实证：`_save_rejected_draft` 的形参叫 `text`，遮蔽了
# 模块级导入的 `sqlalchemy.text`，函数里 `text("INSERT ...")` 变成在对正文
# 字符串做调用，每次抛 `'str' object is not callable`，被 except 吞成一条
# warning。本文件上面所有 mock 了 `_save_rejected_draft` 的用例都测不到它把
# 函数替换掉了——这里直接调用真实函数，只把 session 换成记录型的假对象。
# ---------------------------------------------------------------------------


class _RecordingSession:
    """只记录 execute 的入参；execute 收到的第一个实参若不是 TextClause，立即露馅。"""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[object, object]] = []
        self.committed = False
        self.rolled_back = False
        self._fail = fail

    async def execute(self, stmt, params=None):
        if self._fail:
            raise RuntimeError("db down")
        self.calls.append((stmt, params))

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


def _stub_fetch_one(monkeypatch) -> None:
    monkeypatch.setattr(
        ce,
        "fetch_one",
        AsyncMock(side_effect=[{"next_ver": 4}, {"state_version": 9}]),
    )


@pytest.mark.asyncio
async def test_save_rejected_draft_really_inserts_the_prose(monkeypatch):
    """正文必须真的走 INSERT INTO chapter_versions，且返回 True。"""
    _stub_fetch_one(monkeypatch)
    session = _RecordingSession()
    prose = "他把白布拉平，字念到一半，忽然停住。"
    review = _review("C3_event")

    ok = await ce._save_rejected_draft(
        session, "p1", "c1", prose, review, {}, gate_status="refined"
    )

    assert ok is True
    assert session.committed is True
    assert session.rolled_back is False
    assert len(session.calls) == 2

    insert_stmt, insert_params = session.calls[0]
    # 这正是原来爆掉的地方：形参遮蔽后，这里会是 str 而不是 TextClause。
    assert type(insert_stmt).__name__ == "TextClause"
    assert "INSERT INTO chapter_versions" in str(insert_stmt)
    assert insert_params["content"] == prose
    assert insert_params["cnt"] == ce.count_words(prose)
    assert insert_params["ver"] == 4
    assert insert_params["sv"] == 9
    assert insert_params["gate_status"] == "refined"
    assert "FALSE" in str(insert_stmt), "未过闸草稿必须以 is_current=false 落库"

    update_stmt, update_params = session.calls[1]
    assert type(update_stmt).__name__ == "TextClause"
    assert "UPDATE chapters" in str(update_stmt)
    assert "C3_event" in update_params["detail"], "gate_detail 快照要一起写走"


@pytest.mark.asyncio
async def test_save_rejected_draft_failure_reports_false_and_rolls_back(monkeypatch, caplog):
    """落库失败必须返回 False 并回滚，不许再静默成功。"""
    import logging

    _stub_fetch_one(monkeypatch)
    session = _RecordingSession(fail=True)

    with caplog.at_level(logging.ERROR, logger="noveldirector.chapter_execution"):
        ok = await ce._save_rejected_draft(
            session, "p1", "c1", "正文草稿", _review("C3_event"), {}
        )

    assert ok is False
    assert session.rolled_back is True
    assert session.committed is False
    assert "保存未过闸草稿失败" in caplog.text
    assert "RuntimeError" in caplog.text, "要带堆栈：只有一行消息定位不了根因"


@pytest.mark.asyncio
async def test_refine_reports_when_the_rejected_draft_could_not_be_saved(monkeypatch):
    """精稿落库失败时，`note` 必须明说，`rejected_draft_saved` 必须为 False。"""
    pid, cid = "p_refine_unsaved", "c_refine_unsaved"
    ctx = _ctx(pid, cid, _review("C3_event"))
    _install(pid, cid, ctx)

    monkeypatch.setattr(ce, "run_chapter_editor", AsyncMock(return_value=REFINED))
    monkeypatch.setattr(
        ce, "run_reviewer_v3", AsyncMock(return_value=_review("C3_event"))
    )
    monkeypatch.setattr(ce, "_save_rejected_draft", AsyncMock(return_value=False))
    monkeypatch.setattr(
        ce, "get_or_create_execution_context", AsyncMock(return_value="VIEW")
    )
    try:
        await ce.refine_chapter_with_ai(AsyncMock(), pid, cid, user_id="u")
    finally:
        _drop(pid, cid)

    result = ctx["refine_result"]
    assert result.rejected_draft_saved is False
    assert "落库失败" in result.note
    assert "内存" in result.note
