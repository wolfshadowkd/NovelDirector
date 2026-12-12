"""卷与幕的运行时指针：抬阶、封卷、换幕、现场长出新幕。

这个模块是「卷规划」从纸面变成位移的那一段。它的失败方式都很安静：

- 抬阶没抬上来 → 下一章挂空父级，`plan_next_volume` 永久 409；
- 封卷没写 `end_chapter` → 书架上的卷永远显示「0 章」，作者不知道写完了没有；
- 换幕没换 → 写 200 章还在演第一幕，但页面上一句错都不报。

所以这组用例钉的都是「指针到底动没动、动到哪」，以及三个容易写反的顺序：
**先封卷再换幕**、**章数不够不许提前毕业**、**阶梯走完要现场生成而不是返回空**。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from app.db.session import fetch_one
from app.services import volume_state

USER_ID = "00000000-0000-0000-0000-000000000001"


# ---------------------------------------------------------------------------
# 夹具：一个只有「书 + 第一阶卷 + 三档阶梯」的最小项目
# ---------------------------------------------------------------------------
def _arc(
    arc_id: str,
    order: int,
    *,
    current: bool = False,
    resolved_at: int | None = None,
    max_chapters: int = 8,
) -> dict:
    return {
        "local_key": arc_id,
        "arc_id": arc_id,
        "arc_name": f"第 {order} 幕",
        "order_hint": order,
        "current": current,
        "arc_goal": f"打通第 {order} 个局面",
        "central_tension": f"第 {order} 幕的对抗",
        "entry_leverage": ["一把没配对的钥匙"],
        "exit_conditions": [f"第 {order} 幕的对抗出现不可逆结果"],
        "target_threads": [],
        "target_character_arc_stages": [],
        "tone_and_relief_beat": "",
        "exit_state_shift": f"第 {order} 幕结束后的位移",
        "soft_span": {"min_chapters": 3, "max_chapters": max_chapters},
        "started_at_chapter": None,
        "resolved_at_chapter": resolved_at,
    }


LADDER = [
    {
        "volume_no": 1,
        "title": "第一卷：被清点的人",
        "arena": "清点站",
        "goal": "从被清点者变成清点者",
        "central_conflict": "清点站不承认他有名字",
        "exit_criteria": ["他拿到了清点簿", "清点站承认他有一个名字"],
        "exit_state": "他不再是被清点的人",
        "soft_chapter_budget": {"min_chapters": 8, "max_chapters": 20},
    },
    {
        "volume_no": 2,
        "title": "第二卷：雾港回响",
        "arena": "雾港",
        "goal": "在钟楼再次响起前找出改时间的人",
        "central_conflict": "每个人都在替别人记时间",
        "exit_criteria": ["钟楼的第十四声被拦下"],
        "exit_state": "时间重新属于活人",
        "soft_chapter_budget": {"min_chapters": 10, "max_chapters": 24},
    },
    {
        "volume_no": 3,
        "title": "第三卷：账本上的名字",
        "arena": "旧港码头",
        "goal": "把账本上的名字一个个划掉",
        "central_conflict": "划掉一个名字就少一个证人",
        "exit_criteria": ["账本只剩一个名字"],
        "exit_state": "他知道最后一个名字是谁",
        "soft_chapter_budget": {"min_chapters": 10, "max_chapters": 24},
    },
]


async def _seed(
    session,
    *,
    ladder: list[dict] | None = None,
    arcs: list[dict] | None = None,
    materialize_volume: bool = True,
    volume_status: str = "active",
    start_chapter: int = 1,
    chapters: int = 0,
    chapter_status: str = "finalized",
) -> str:
    """建一个项目：书目标 + 阶梯 + （可选）已物化的第一阶卷 + N 章。

    `chapters` 只用来让 `chapters_in_volume` 之外的统计（章数、定稿数）有东西可数；
    卷的章数判断走 `start_chapter` + 章号，不依赖这些行。
    """
    project_id = str(uuid.uuid4())
    await session.execute(
        text(
            """
            INSERT INTO projects (id, user_id, title, seed_idea, genre_primary,
                                  status, state_version, volume_ladder,
                                  narrative_architecture, created_at, updated_at)
            VALUES (:pid, :uid, '卷状态机测试', '清点站', 'suspense',
                    'serializing', 0, CAST(:ladder AS JSONB),
                    CAST(:arch AS JSONB), now(), now())
            """
        ),
        {
            "pid": project_id,
            "uid": USER_ID,
            "ladder": json.dumps(ladder if ladder is not None else LADDER),
            "arch": json.dumps({"story_arcs": arcs if arcs is not None else []}),
        },
    )

    book_goal = str(uuid.uuid4())
    await session.execute(
        text(
            """
            INSERT INTO goals (id, project_id, level, ref_no, title, description,
                               status, progress, structural_completion)
            VALUES (:gid, :pid, 'book', 1, '全书', '把清点站拆掉', 'active', 0, 0)
            """
        ),
        {"gid": book_goal, "pid": project_id},
    )

    volume_id = None
    if materialize_volume:
        first = (ladder if ladder is not None else LADDER)[0]
        volume_id = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO goals (id, project_id, parent_id, level, ref_no, title,
                                   description, status, progress,
                                   structural_completion, start_chapter,
                                   completion_detail)
                VALUES (:gid, :pid, :parent, 'volume', 1, :title, :desc, :st,
                        5, 0.05, :start, CAST(:detail AS JSONB))
                """
            ),
            {
                "gid": volume_id,
                "pid": project_id,
                "parent": book_goal,
                "title": first["title"],
                "desc": first["goal"],
                "st": volume_status,
                "start": start_chapter,
                "detail": json.dumps(
                    {
                        "arena": first["arena"],
                        "central_conflict": first["central_conflict"],
                        "exit_criteria": first["exit_criteria"],
                        "soft_chapter_budget": first["soft_chapter_budget"],
                        "source": "ladder",
                    }
                ),
            },
        )

    for no in range(1, chapters + 1):
        goal_id = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO goals (id, project_id, parent_id, level, ref_no, title,
                                   description, status)
                VALUES (:gid, :pid, :parent, 'chapter', :no, :title, '本章目标', 'active')
                """
            ),
            {
                "gid": goal_id,
                "pid": project_id,
                "parent": volume_id,
                "no": no,
                "title": f"第 {no} 章",
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO chapters (id, project_id, chapter_no, title, status, goal_id)
                VALUES (:cid, :pid, :no, :title, :st, :gid)
                """
            ),
            {
                "cid": str(uuid.uuid4()),
                "pid": project_id,
                "no": no,
                "title": f"第 {no} 章",
                "st": chapter_status,
                "gid": goal_id,
            },
        )

    await session.commit()
    return project_id


async def _volume(session, project_id: str, ref_no: int) -> dict | None:
    return await fetch_one(
        session,
        "SELECT ref_no, title, status, start_chapter, end_chapter, completion_detail "
        "FROM goals WHERE project_id = :pid AND level = 'volume' AND ref_no = :ref",
        pid=project_id,
        ref=ref_no,
    )


async def _arcs(session, project_id: str) -> list[dict]:
    row = await fetch_one(
        session,
        "SELECT narrative_architecture FROM projects WHERE id = :pid",
        pid=project_id,
    )
    return ((row or {}).get("narrative_architecture") or {}).get("story_arcs") or []


# ---------------------------------------------------------------------------
# 纯函数：预算与章数
# ---------------------------------------------------------------------------
class TestBudget:
    def test_chapters_are_counted_from_the_recorded_start(self):
        volume = {"start_chapter": 11}
        assert volume_state.chapters_in_volume(volume, 11) == 1
        assert volume_state.chapters_in_volume(volume, 20) == 10

    def test_missing_start_falls_back_to_one(self):
        assert volume_state.chapters_in_volume({"start_chapter": None}, 4) == 4
        assert volume_state.chapters_in_volume(None, 4) == 0

    def test_climax_triggers_at_three_quarters_of_the_ceiling(self):
        volume = {
            "start_chapter": 1,
            "completion_detail": {"soft_chapter_budget": {"min_chapters": 8, "max_chapters": 20}},
        }
        # 20 * 0.75 = 15
        assert volume_state.needs_climax(volume, 14) is False
        assert volume_state.needs_climax(volume, 15) is True

    def test_climax_never_triggers_before_the_floor(self):
        """上限低到 75% 已经低于下限时，以下限为准——否则第 1 章就要总爆发。"""
        volume = {
            "start_chapter": 1,
            "completion_detail": {"soft_chapter_budget": {"min_chapters": 10, "max_chapters": 12}},
        }
        assert volume_state.needs_climax(volume, 8) is False
        assert volume_state.needs_climax(volume, 10) is True

    def test_volume_without_a_budget_never_demands_a_climax(self):
        assert volume_state.needs_climax({"start_chapter": 1}, 99) is False

    def test_budget_tolerates_a_json_string(self):
        volume = {
            "completion_detail": json.dumps(
                {"soft_chapter_budget": {"min_chapters": "8", "max_chapters": "20"}}
            )
        }
        assert volume_state._budget(volume) == {"min_chapters": 8, "max_chapters": 20}


class TestArcLength:
    def test_current_arc_is_the_one_flagged(self):
        arcs = [_arc("arc_01", 1), _arc("arc_02", 2, current=True)]
        assert volume_state.current_arc({"story_arcs": arcs})["arc_id"] == "arc_02"
        assert volume_state.current_arc({"story_arcs": []}) is None
        assert volume_state.current_arc(None) is None

    def test_arc_chapters_need_a_started_pointer(self):
        arc = _arc("arc_01", 1, current=True)
        # 没写过 `started_at_chapter` 的幕（架构确认派生出来的第一幕）按全书第 1 章算。
        # 按「本章是第一幕的第一章」兜底会让 `arc_is_overlong` 永远 False，
        # 「条件不可达时强制收束」这条唯一出口就形同不存在。
        assert volume_state.arc_chapters(arc, 5) == 5
        arc["started_at_chapter"] = 5
        assert volume_state.arc_chapters(arc, 8) == 4

    def test_overlong_uses_the_arcs_own_span(self):
        arc = {**_arc("arc_01", 1, current=True), "started_at_chapter": 1}
        assert volume_state.arc_is_overlong(arc, 4) is False
        assert volume_state.arc_is_overlong(arc, 8) is True

    def test_overlong_falls_back_to_a_default_ceiling(self):
        """没有 soft_span 的幕也要有出口，否则条件不可达时全书卡死在一幕里。"""
        arc = {
            "arc_id": "arc_01",
            "current": True,
            "started_at_chapter": 1,
            "soft_span": {},
        }
        assert volume_state.arc_is_overlong(arc, 11) is False
        assert volume_state.arc_is_overlong(arc, 12) is True

    def test_no_arc_is_never_overlong(self):
        assert volume_state.arc_is_overlong(None, 999) is False


class TestFallbackArc:
    def test_fallback_arc_does_not_invent_plot(self):
        """兜底幕的退出条件必须「一定会在几章内达成」，否则它自己就是下一个死锁。"""
        arc = volume_state.fallback_arc([_arc("arc_01", 1, current=True)], {"description": "拆掉清点站"})
        assert arc["order_hint"] == 2
        assert arc["current"] is True
        assert arc["arc_id"] == "arc_02"
        assert arc["exit_conditions"] == ["本幕的对抗出现一个不可逆的结果"]
        assert arc["arc_goal"] == "拆掉清点站"

    def test_fallback_arc_id_skips_taken_ids(self):
        taken = [_arc("arc_01", 1), _arc("arc_02", 2), _arc("arc_02b", 3)]
        arc = volume_state.fallback_arc(taken, None)
        assert arc["arc_id"] == "arc_04"
        assert arc["order_hint"] == 4


# ---------------------------------------------------------------------------
# 抬阶：建书只物化第一阶，之后每封一卷抬一阶
# ---------------------------------------------------------------------------
class TestEnsureActiveVolume:
    @pytest.mark.asyncio
    async def test_returns_the_volume_already_being_written(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session)
            volume = await volume_state.ensure_active_volume(session, pid, chapter_no=3)
            assert volume["ref_no"] == 1
            # 幂等：再问一次不会多出一行
            again = await volume_state.ensure_active_volume(session, pid, chapter_no=3)
            assert again["id"] == volume["id"]

    @pytest.mark.asyncio
    async def test_lifts_the_next_tier_when_none_is_active(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, volume_status="achieved", chapters=20)
            volume = await volume_state.ensure_active_volume(session, pid, chapter_no=21)

            assert volume["ref_no"] == 2
            assert volume["status"] == "active"
            assert volume["start_chapter"] == 21
            # 阶梯里的设计字段要一起搬进卷行，否则终稿对账读不到毕业条件
            row = await _volume(session, pid, 2)
            assert row["title"] == "第二卷：雾港回响"
            assert row["completion_detail"]["arena"] == "雾港"
            assert row["completion_detail"]["exit_criteria"] == ["钟楼的第十四声被拦下"]

    @pytest.mark.asyncio
    async def test_ladder_exhausted_falls_back_to_a_book_goal_volume(self, session_factory):
        """阶梯走完还有新章要写：宁可给个粗卷名，也不能让章节挂空父级。"""
        async with session_factory() as session:
            pid = await _seed(session, volume_status="achieved", chapters=40)
            # 手工把 2、3 阶也封掉
            for ref in (2, 3):
                await volume_state.ensure_active_volume(session, pid, chapter_no=ref * 10)
                await volume_state.close_volume(session, pid, chapter_no=ref * 10 + 5)
            await session.commit()

            volume = await volume_state.ensure_active_volume(session, pid, chapter_no=41)
            assert volume["ref_no"] == 4
            assert volume["title"] == "第 4 卷"
            row = await _volume(session, pid, 4)
            assert row["completion_detail"]["source"] == "book_goal"
            assert row["completion_detail"]["exit_criteria"] == []

    @pytest.mark.asyncio
    async def test_does_not_touch_an_already_closed_volume(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, chapters=20)
            await volume_state.close_volume(session, pid, chapter_no=20)
            await session.commit()

            first = await _volume(session, pid, 1)
            assert first["status"] == "achieved"
            assert first["end_chapter"] == 20


# ---------------------------------------------------------------------------
# 封卷：章号范围在这一刻成为事实
# ---------------------------------------------------------------------------
class TestCloseVolume:
    @pytest.mark.asyncio
    async def test_writes_the_end_chapter_and_the_close_evidence(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, start_chapter=1, chapters=18)
            out = await volume_state.close_volume(
                session,
                pid,
                chapter_no=18,
                summary="他拿到了清点簿",
                evidence="第 18 章末他翻开簿子念出自己的名字",
            )
            await session.commit()

            assert out["closed"]["ref_no"] == 1
            row = await _volume(session, pid, 1)
            assert row["status"] == "achieved"
            assert row["start_chapter"] == 1
            assert row["end_chapter"] == 18
            assert row["completion_detail"]["closed_at_chapter"] == 18
            assert row["completion_detail"]["close_summary"] == "他拿到了清点簿"
            assert "念出自己的名字" in row["completion_detail"]["close_evidence"]
            # 设计字段不能被封卷覆盖掉：作者还要拿它复查这一卷是怎么写的
            assert row["completion_detail"]["exit_criteria"]

    @pytest.mark.asyncio
    async def test_closing_immediately_lifts_the_next_tier(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, chapters=18)
            out = await volume_state.close_volume(session, pid, chapter_no=18)
            await session.commit()

            assert out["next"]["ref_no"] == 2
            assert out["next"]["start_chapter"] == 19

    @pytest.mark.asyncio
    async def test_closing_a_project_without_a_volume_is_a_no_op(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, materialize_volume=False)
            out = await volume_state.close_volume(session, pid, chapter_no=5)
            assert out == {"closed": None, "next": None}


# ---------------------------------------------------------------------------
# 换幕：先抬架构里写好的层级，抬完了才现场生成
# ---------------------------------------------------------------------------
class TestAdvanceArc:
    @pytest.mark.asyncio
    async def test_lifts_the_next_unresolved_tier(self, session_factory):
        arcs = [
            _arc("arc_01", 1, current=True),
            _arc("arc_02", 2),
            _arc("arc_03", 3),
        ]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=8)
            nxt = await volume_state.advance_arc(
                session,
                pid,
                chapter_no=9,
                resolved_at_chapter=8,
                evidence="清点站承认他有一个名字",
            )
            await session.commit()

            assert nxt["arc_id"] == "arc_02"
            stored = {arc["arc_id"]: arc for arc in await _arcs(session, pid)}
            assert stored["arc_01"]["current"] is False
            assert stored["arc_01"]["resolved_at_chapter"] == 8
            assert stored["arc_01"]["exit_evidence"] == "清点站承认他有一个名字"
            assert stored["arc_02"]["current"] is True
            assert stored["arc_02"]["started_at_chapter"] == 9
            assert stored["arc_03"]["current"] is False

    @pytest.mark.asyncio
    async def test_resolved_and_started_chapter_are_two_different_facts(self, session_factory):
        """上一幕被第 8 章结束、下一幕从第 9 章开始——不能共用一个章号。"""
        arcs = [_arc("arc_01", 1, current=True), _arc("arc_02", 2)]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=8)
            # 省略 `resolved_at_chapter` 时默认就是 `chapter_no`（补抬指针的场景）
            await volume_state.advance_arc(session, pid, chapter_no=9)
            await session.commit()
            stored = {arc["arc_id"]: arc for arc in await _arcs(session, pid)}
            assert stored["arc_01"]["resolved_at_chapter"] == 9
            assert stored["arc_02"]["started_at_chapter"] == 9

    @pytest.mark.asyncio
    async def test_never_reopens_a_resolved_arc(self, session_factory):
        """已解决的幕保留 `resolved_at_chapter`，重算时也不能再被抬上来。"""
        arcs = [
            _arc("arc_01", 1, current=True),
            _arc("arc_02", 2, resolved_at=5),
            _arc("arc_03", 3),
        ]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=8)
            nxt = await volume_state.advance_arc(session, pid, chapter_no=9)
            await session.commit()
            assert nxt["arc_id"] == "arc_03"

    @pytest.mark.asyncio
    async def test_writes_only_the_story_arcs_key(self, session_factory):
        """指针推进不该顺手把架构里别的块也重算一遍。"""
        async with session_factory() as session:
            pid = await _seed(session, arcs=[_arc("arc_01", 1, current=True)], chapters=4)
            await session.execute(
                text(
                    "UPDATE projects SET narrative_architecture = jsonb_set("
                    "narrative_architecture, '{ending_requirements}', "
                    "CAST(:end AS JSONB), true) WHERE id = :pid"
                ),
                {"pid": pid, "end": json.dumps({"terminal_state": "清点站消失"})},
            )
            await session.commit()

            await volume_state.advance_arc(session, pid, chapter_no=5)
            await session.commit()

            row = await fetch_one(
                session,
                "SELECT narrative_architecture FROM projects WHERE id = :pid",
                pid=pid,
            )
            assert row["narrative_architecture"]["ending_requirements"] == {
                "terminal_state": "清点站消失"
            }

    @pytest.mark.asyncio
    async def test_ladder_exhausted_grows_a_new_arc(self, session_factory):
        """阶梯走完、卷还没封：现场长出新的一幕，不能返回空。"""
        async with session_factory() as session:
            pid = await _seed(session, arcs=[_arc("arc_01", 1, current=True)], chapters=8)
            grown = await volume_state.advance_arc(
                session, pid, chapter_no=9, volume={"description": "拆掉清点站"}
            )
            await session.commit()

            assert grown is not None
            assert grown["arc_id"] == "arc_02"
            assert grown["current"] is True
            assert grown["arc_goal"]  # 模型或兜底都必须给出一句目标

            stored = await _arcs(session, pid)
            assert len(stored) == 2
            assert [arc["current"] for arc in stored] == [False, True]

    @pytest.mark.asyncio
    async def test_no_architecture_means_no_arc_pointer(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, arcs=[], chapters=4)
            assert await volume_state.advance_arc(session, pid, chapter_no=5) is None


# ---------------------------------------------------------------------------
# 编排：一章定稿之后先封卷、再换幕
# ---------------------------------------------------------------------------
class TestAdvanceAfterChapter:
    @pytest.mark.asyncio
    async def test_graduation_closes_the_volume_before_moving_the_arc(self, session_factory):
        """同一章既满足幕退出又满足卷毕业：直接封卷，不留「开一章就结束」的空幕。"""
        arcs = [_arc("arc_01", 1, current=True), _arc("arc_02", 2)]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=10)
            report = await volume_state.advance_after_chapter(
                session,
                pid,
                chapter_no=10,
                arc_met=True,
                arc_evidence="清点站承认他有一个名字",
                volume_graduated=True,
                volume_evidence="他拿到了清点簿",
                summary="第一卷收束",
            )

            assert report["volume_closed"]["ref_no"] == 1
            assert report["next_volume"]["ref_no"] == 2
            assert report["graduation_pending"] is False
            # 换幕发生在下一章，而且换的是「新卷里该演的那一幕」
            assert report["arc_advanced"] is not None
            assert report["arc_advanced"]["started_at_chapter"] == 11

            stored = {arc["arc_id"]: arc for arc in await _arcs(session, pid)}
            assert stored["arc_01"]["resolved_at_chapter"] == 10
            assert stored["arc_02"]["current"] is True

    @pytest.mark.asyncio
    async def test_graduating_below_the_floor_does_not_close(self, session_factory):
        """毕业条件满足了但这一卷还太短：记一笔给作者看，不自动封卷。"""
        async with session_factory() as session:
            pid = await _seed(session, chapters=3)
            report = await volume_state.advance_after_chapter(
                session,
                pid,
                chapter_no=3,
                volume_graduated=True,
                volume_evidence="他提前拿到了清点簿",
            )

            assert report["volume_closed"] is None
            assert report["graduation_pending"] is True
            row = await _volume(session, pid, 1)
            assert row["status"] == "active"
            assert row["completion_detail"]["graduation_met_at_chapter"] == 3

    @pytest.mark.asyncio
    async def test_overlong_arc_is_forced_to_conclude(self, session_factory):
        """幕长超过上限仍未判定达成 → 强制收束。没有这个出口，条件不可达就卡死。"""
        arcs = [_arc("arc_01", 1, current=True, max_chapters=6), _arc("arc_02", 2)]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=6)
            report = await volume_state.advance_after_chapter(
                session, pid, chapter_no=6, arc_met=False
            )

            assert report["arc_advanced"]["arc_id"] == "arc_02"
            stored = {arc["arc_id"]: arc for arc in await _arcs(session, pid)}
            assert stored["arc_01"]["resolved_at_chapter"] == 6
            assert stored["arc_01"]["exit_evidence"] == "幕长超过上限，强制收束"

    @pytest.mark.asyncio
    async def test_nothing_moves_when_nothing_was_met(self, session_factory):
        arcs = [_arc("arc_01", 1, current=True), _arc("arc_02", 2)]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=2)
            report = await volume_state.advance_after_chapter(session, pid, chapter_no=2)

            assert report == {
                "chapter_no": 2,
                "volume_closed": None,
                "next_volume": None,
                "arc_advanced": None,
                "graduation_pending": False,
                "climax_due": False,
            }
            row = await _volume(session, pid, 1)
            assert row["status"] == "active"
            assert row["end_chapter"] is None

    @pytest.mark.asyncio
    async def test_reports_the_climax_being_due_without_touching_the_plot(
        self, session_factory
    ):
        """75% 规则只报告，不自动改情节：指针层替作者决定「该总爆发了」是越权。"""
        arcs = [_arc("arc_01", 1, current=True, max_chapters=30)]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=15)
            # 预算 8~20，75% = 15
            report = await volume_state.advance_after_chapter(session, pid, chapter_no=15)
            assert report["climax_due"] is True
            assert report["arc_advanced"] is None

            early = await volume_state.advance_after_chapter(session, pid, chapter_no=9)
            assert early["climax_due"] is False

    @pytest.mark.asyncio
    async def test_a_project_without_any_volume_gets_one(self, session_factory):
        """旧项目（建书时一卷都没物化）也要能推进：先补一卷，再往下走。"""
        async with session_factory() as session:
            pid = await _seed(session, materialize_volume=False, chapters=1)
            report = await volume_state.advance_after_chapter(session, pid, chapter_no=1)
            assert report["volume_closed"] is None
            row = await _volume(session, pid, 1)
            assert row is not None
            assert row["status"] == "active"


# ---------------------------------------------------------------------------
# 给终稿对账的两段提示
# ---------------------------------------------------------------------------
class TestCommitterContext:
    @pytest.mark.asyncio
    async def test_carries_both_the_arc_exit_and_the_volume_graduation(self, session_factory):
        arcs = [_arc("arc_01", 1, current=True)]
        async with session_factory() as session:
            pid = await _seed(session, arcs=arcs, chapters=1)
            arc_block, volume_block = await volume_state.committer_context(session, pid)

            assert "当前幕的退出条件" in arc_block
            assert "第 1 幕的对抗出现不可逆结果" in arc_block
            assert "任意一条" in arc_block
            assert "当前卷的毕业条件" in volume_block
            assert "他拿到了清点簿" in volume_block
            assert "拿不准就判未毕业" in volume_block

    @pytest.mark.asyncio
    async def test_says_so_when_there_is_nothing_to_judge(self, session_factory):
        """没有条件时必须明说「一律判未毕业」，不能让模型自己去猜。"""
        async with session_factory() as session:
            pid = await _seed(session, arcs=[], materialize_volume=False)
            arc_block, volume_block = await volume_state.committer_context(session, pid)
            assert arc_block == ""
            assert volume_block == ""

    @pytest.mark.asyncio
    async def test_volume_without_criteria_never_graduates(self, session_factory):
        async with session_factory() as session:
            pid = await _seed(session, arcs=[], chapters=1)
            await session.execute(
                text(
                    "UPDATE goals SET completion_detail = '{}'::jsonb "
                    "WHERE project_id = :pid AND level = 'volume'"
                ),
                {"pid": pid},
            )
            await session.commit()

            _, volume_block = await volume_state.committer_context(session, pid)
            assert "没有登记毕业条件，一律判未毕业" in volume_block
