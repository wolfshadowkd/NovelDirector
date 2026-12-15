"""续排下一章：建书只排当前章，所以「下一章在哪」必须由上一章结算回答。

这一组不碰 DB：`ensure_next_chapter` 的每条分支都是「读库 → 判断 → 写库」，
用假的 fetch_one 驱动，钉住判断本身——尤其是「不重复建章」和「生成失败不静默」。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.services import next_chapter


def _patch(monkeypatch, *, open_chapter=None, counts=(1, 1), project=None, plan=None):
    async def fake_fetch_one(_session, sql, **params):  # noqa: ARG001
        if "status = 'outlined'" in sql:
            return open_chapter
        if "COUNT(*) AS total" in sql:
            return {"total": counts[0], "done": counts[1]}
        if "SELECT p.id, p.title" in sql:
            return project
        if "plan_snapshot FROM plan_versions" in sql:
            return plan
        return None

    monkeypatch.setattr(next_chapter, "fetch_one", fake_fetch_one)


@pytest.mark.asyncio
async def test_returns_an_already_planned_chapter_without_calling_the_model(monkeypatch):
    _patch(monkeypatch, open_chapter={"id": "ch2", "chapter_no": 2})
    called = AsyncMock()
    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", called)

    out = await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert out == {
        "created": False,
        "chapter_id": "ch2",
        "chapter_no": 2,
        "source": "planned",
    }
    called.assert_not_called()


@pytest.mark.asyncio
async def test_does_not_plan_ahead_while_a_chapter_is_in_flight(monkeypatch):
    """还有没定稿的章时，「下一章」就是当前这一章——不该再排一章。"""
    _patch(monkeypatch, counts=(3, 1))
    called = AsyncMock()
    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", called)

    out = await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert out["source"] == "in_flight"
    assert out["created"] is False
    called.assert_not_called()


@pytest.mark.asyncio
async def test_generation_failure_is_reported_not_swallowed(monkeypatch):
    """排不出来要带上原因：静默「没有下一章」会让作者以为写完就卡死了。"""
    _patch(
        monkeypatch,
        counts=(1, 1),
        project={
            "id": "p1",
            "title": "书",
            "genre_primary": "末世",
            "platform_id": None,
            "setup_state": {},
            "narrative_architecture": {},
            "current_plan_version_id": "pv1",
            "chapter_word_target": 2500,
        },
    )

    async def boom(*_a, **_k):
        raise RuntimeError("model down")

    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", boom)
    monkeypatch.setattr(
        "app.services.chapter_execution._load_or_init_runtime_state",
        AsyncMock(return_value=(None, {}, {}, None)),
    )
    # canon 这条支路不是本用例的对象，而且它会真的去查库——直接钉成"没有 canon"。
    monkeypatch.setattr(
        "app.services.story_pressure.load_or_create_canon", AsyncMock(return_value=None)
    )

    out = await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert out["created"] is False
    assert out["source"] == "generation_failed"
    assert "model down" in out["error"]


_PROJECT = {
    "id": "p1",
    "title": "书",
    "genre_primary": "末世",
    "platform_id": None,
    "setup_state": {},
    "narrative_architecture": {},
    "current_plan_version_id": "pv1",
    "chapter_word_target": 2500,
}


def _canon():
    from app.schemas.pressure import Antagonist, Clock, CostEntry, KillRule, PressureCanon

    return PressureCanon(
        genre_kill_rules=[
            KillRule(
                rule_id="kr_01",
                threat="感染者",
                how_it_kills="循声围拢",
                how_to_survive="熄灯贴墙",
                tell="铁皮先响三下",
            )
        ],
        antagonists=[
            Antagonist(
                antagonist_id="ant_01",
                name="刀疤",
                want="抢走备用电源",
                method_pool=["正面拦截"],
                resource="七个人两条枪",
                weakness="怕火",
            )
        ],
        clock_pool=[
            Clock(
                clock_id="clk_01",
                name="断电倒计时",
                total_hours=6,
                visible_signal="走廊灯每十分钟暗一格",
                on_expire="所有电子锁失效",
            )
        ],
        cost_table=[CostEntry(cost_id="cost_01", action="使用机制", cost="忘记顾言的名字")],
    )


@pytest.mark.asyncio
async def test_l0_canon_is_forwarded_into_the_blueprint_prompt(monkeypatch):
    """蓝图必须拿到 L0 菜单，否则模型只能凭空发明 `cost_xxx` / `char_xxx`。

    2026-12-12 实录：这一处漏传 `pressure_canon`，于是
    `build_l1_instruction`（对手名册 / 代价表 / 倒计时池）从未进过提示词，
    `_attach_chapter_pressure`（收敛 + 校验 + 从 canon 补齐）从未运行。
    模型照着 schema 里那句「引用 PressureCanon.cost_table[].cost_id」自己编了
    `cost_dangji_peie_koujian` 这种 slug，界面上只能显示原始 id。
    """
    _patch(monkeypatch, counts=(1, 1), project=_PROJECT)
    monkeypatch.setattr(
        "app.services.chapter_execution._load_or_init_runtime_state",
        AsyncMock(return_value=(None, {}, {}, None)),
    )
    monkeypatch.setattr(
        "app.services.story_pressure.load_or_create_canon",
        AsyncMock(return_value=_canon()),
    )
    seen: dict = {}

    async def fake_generate(**kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", fake_generate)

    await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert seen.get("pressure_canon") is not None, "canon 没传进去，模型就看不到代价表"
    assert seen["pressure_canon"].cost_table[0].cost_id == "cost_01"


@pytest.mark.asyncio
async def test_canon_read_failure_blocks_chapter_planning(monkeypatch):
    """压力法则是 L1 对抗层的正典：读不出来就报错，不能排一张「没有对手」的假卡。

    真实模型拿不出合格 canon 时 `generate_pressure_canon` 已经抛错（见
    `story_pressure`）；这里如果再把异常吞掉，蓝图就会在没有 L0 名册的情况下
    凭空发明对手与代价 id，作者拿到的是看上去排好了、其实没有对抗层的局面卡。
    """
    _patch(monkeypatch, counts=(1, 1), project=_PROJECT)
    monkeypatch.setattr(
        "app.services.chapter_execution._load_or_init_runtime_state",
        AsyncMock(return_value=(None, {}, {}, None)),
    )
    monkeypatch.setattr(
        "app.services.chapter_plan._ensure_bible_expanded",
        AsyncMock(return_value={"waves": [], "error": "", "module_status": {}, "problems": []}),
    )
    monkeypatch.setattr(
        "app.services.story_pressure.load_or_create_canon",
        AsyncMock(side_effect=RuntimeError("db down")),
    )
    called = AsyncMock()
    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", called)

    with pytest.raises(RuntimeError):
        await next_chapter.ensure_next_chapter(AsyncMock(), "p1")
    called.assert_not_called()


# --------------------------------------------------------------------------- #
# 演出卡补全的时机（2026-12-13）
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_cast_prep_runs_after_the_blueprint_and_only_for_named_ids(monkeypatch):
    """演出卡补在**排卡之后**，且只补蓝图点名的实体。

    补在排卡之前时，`build_context()` 里没有章节信息，只能按"核心档位全员 +
    此刻在场 + 开局地点 + 背包道具"这个超集猜——实测一个三章的书，猜出来的名单
    里有一半这一章根本没戏，白烧一次调用。名单是蓝图的产出，所以顺序不能反。
    """
    from app.schemas.arc_blueprint import ArcBlueprintV3, ChapterBlueprint

    _patch(monkeypatch, project=_PROJECT)
    monkeypatch.setattr(
        "app.services.chapter_execution._load_or_init_runtime_state",
        AsyncMock(return_value=(None, {}, {}, None)),
    )
    monkeypatch.setattr(
        "app.services.story_pressure.load_or_create_canon", AsyncMock(return_value=None)
    )
    # 扩写那一步不是本用例的对象，而且它会真的去读 Bible——直接钉成"不用补"。
    monkeypatch.setattr(
        "app.services.chapter_plan._ensure_bible_expanded",
        AsyncMock(return_value={"waves": [], "error": "", "module_status": {}, "problems": []}),
    )
    order: list[str] = []

    async def fake_generate(**_kwargs):  # noqa: ANN003
        order.append("blueprint")
        return ArcBlueprintV3(
            arc_summary="弧光摘要",
            chapters=[
                ChapterBlueprint(
                    chapter_no=1,
                    working_title="第一章",
                    chapter_goal="目标",
                    entry_premise="起点",
                    involved_character_ids=["char_qinjiu"],
                    involved_location_ids=["loc_duanqiang"],
                    involved_item_ids=["item_tiepian"],
                    involved_faction_ids=["fac_huidong"],
                )
            ],
        )

    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", fake_generate)
    seen: dict = {}

    async def fake_cast(_session, _pid, **kwargs):  # noqa: ANN001, ANN003
        order.append("cast")
        seen.update(kwargs)
        return {"written": 0, "error": ""}

    monkeypatch.setattr("app.services.cast_prep.ensure_cast_ready", fake_cast)

    chapter, summary = await next_chapter._generate_card(
        AsyncMock(), "p1", chapter_no=1, user_id=None
    )

    assert order == ["blueprint", "cast"], "名单是蓝图的产出，补全必须排在其后"
    assert seen["only_ids"] == [
        "char_qinjiu",
        "loc_duanqiang",
        "item_tiepian",
        "fac_huidong",
    ]
    assert chapter.working_title == "第一章"
    assert summary == "弧光摘要"


@pytest.mark.asyncio
async def test_cast_prep_failure_does_not_block_the_chapter(monkeypatch):
    """演出卡是加成不是前提：补不上也要把局面卡交出去。"""
    from app.schemas.arc_blueprint import ArcBlueprintV3, ChapterBlueprint

    _patch(monkeypatch, project=_PROJECT)
    monkeypatch.setattr(
        "app.services.chapter_execution._load_or_init_runtime_state",
        AsyncMock(return_value=(None, {}, {}, None)),
    )
    monkeypatch.setattr(
        "app.services.story_pressure.load_or_create_canon", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "app.services.chapter_plan._ensure_bible_expanded",
        AsyncMock(return_value={"waves": [], "error": "", "module_status": {}, "problems": []}),
    )
    monkeypatch.setattr(
        "app.services.arc_blueprint.generate_arc_blueprint_v3",
        AsyncMock(
            return_value=ArcBlueprintV3(
                arc_summary="弧光摘要",
                chapters=[
                    ChapterBlueprint(
                        chapter_no=1,
                        working_title="第一章",
                        chapter_goal="目标",
                        entry_premise="起点",
                    )
                ],
            )
        ),
    )
    monkeypatch.setattr(
        "app.services.cast_prep.ensure_cast_ready",
        AsyncMock(side_effect=RuntimeError("model down")),
    )

    chapter, summary = await next_chapter._generate_card(
        AsyncMock(), "p1", chapter_no=1, user_id=None
    )

    assert chapter.working_title == "第一章"
    assert summary == "弧光摘要"


# --------------------------------------------------------------------------- #
# 重排这一章的局面卡（作者对现有卡不满意）
# --------------------------------------------------------------------------- #


class _FakeBlueprint:
    """只实现 `regenerate_chapter_card` 用到的那两处接口。"""

    def __init__(self, title: str, **extra):
        self.working_title = title
        self._extra = extra

    def model_dump(self, mode: str = "python"):  # noqa: ARG002
        return {"working_title": self.working_title, **self._extra}


def _patch_regenerate(monkeypatch, *, bp=None, fail_with: str = "", commit_error=None):
    """把重排路径上的四个外部依赖换成假的，返回 (snapshot, session)。"""
    if fail_with:
        generate = AsyncMock(return_value={"error": fail_with})
    else:
        generate = AsyncMock(return_value=(bp, "弧光摘要"))
    monkeypatch.setattr(next_chapter, "_generate_card", generate)

    async def fake_fetch_one(_session, sql, **params):  # noqa: ARG001
        if "FROM goals g" in sql:
            return {"id": "goal_1", "title": "第一卷"}
        return None

    monkeypatch.setattr(next_chapter, "fetch_one", fake_fetch_one)

    snapshot = AsyncMock()
    monkeypatch.setattr(next_chapter, "_snapshot_with_chapter", snapshot)

    session = AsyncMock()
    if commit_error is not None:
        session.commit.side_effect = commit_error
    return generate, snapshot, session


@pytest.mark.asyncio
async def test_regenerate_writes_a_new_plan_version(monkeypatch):
    """必须新开版本：旧卡留着，作者回滚时才看得到"当初那张卡长什么样"。"""
    generate, snapshot, session = _patch_regenerate(
        monkeypatch, bp=_FakeBlueprint("新的章名", beats=[])
    )

    out = await next_chapter.regenerate_chapter_card(
        session, "p1", "ch1", chapter_no=1
    )

    assert out["ok"] is True
    assert out["payload"]["title"] == "新的章名"
    assert out["arc_summary"] == "弧光摘要"
    assert snapshot.await_args.kwargs["new_version"] is True
    assert snapshot.await_args.kwargs["volume"] == {"id": "goal_1", "title": "第一卷"}
    generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_regenerate_updates_chapter_title(monkeypatch):
    """侧栏标题不跟着改，作者会以为重排没生效。"""
    _generate, _snapshot, session = _patch_regenerate(
        monkeypatch, bp=_FakeBlueprint("改过的章名")
    )

    await next_chapter.regenerate_chapter_card(session, "p1", "ch1", chapter_no=1)

    sql, params = session.execute.await_args.args[0], session.execute.await_args.args[1]
    assert "UPDATE chapters SET title" in str(sql)
    assert params == {"title": "改过的章名", "cid": "ch1"}


@pytest.mark.asyncio
async def test_regenerate_falls_back_to_placeholder_title(monkeypatch):
    _generate, _snapshot, session = _patch_regenerate(monkeypatch, bp=_FakeBlueprint(""))

    out = await next_chapter.regenerate_chapter_card(session, "p1", "ch1", chapter_no=1)

    assert out["payload"]["title"] == "未命名章节"


@pytest.mark.asyncio
async def test_regenerate_failure_returns_reason_without_writing(monkeypatch):
    """排不出来要带原因回去，而且不能写半张卡进库。"""
    _generate, snapshot, session = _patch_regenerate(monkeypatch, fail_with="模型没有给出可用的局面卡")

    out = await next_chapter.regenerate_chapter_card(session, "p1", "ch1", chapter_no=1)

    assert out["ok"] is False
    assert out["payload"] is None
    assert "模型没有给出可用的局面卡" in out["error"]
    snapshot.assert_not_awaited()
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_regenerate_write_failure_keeps_result_for_this_session(monkeypatch):
    """写库失败不回滚内存结果：本次会话仍按新卡推演，但要告警说清楚。"""
    _generate, _snapshot, session = _patch_regenerate(
        monkeypatch, bp=_FakeBlueprint("新的章名"), commit_error=RuntimeError("db down")
    )

    out = await next_chapter.regenerate_chapter_card(session, "p1", "ch1", chapter_no=1)

    assert out["ok"] is True
    assert out["payload"]["title"] == "新的章名"
    assert "写库失败" in out["error"]
    session.rollback.assert_awaited()
