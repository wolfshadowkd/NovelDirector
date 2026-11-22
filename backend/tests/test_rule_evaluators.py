"""判定器的口径：三条规则曾各自「看起来在判、其实没判」。

三条都不是笔误，而是**判定器与它想表达的意思之间少了一步**：

1. `timeline.order` 取了顺序值却从不比较 → 每条有因果链的事件都被盖章违规；
2. `entities.exit` 的豁免参数默认 0，`chapter_no > 0` 恒成立 → 规则永不生效；
3. `knowledge.permission` 的「短句复述」分支只比长度、不比内容 → 长度相当的
   无关段落被判成泄密，而这是 hard 档，误判直接拦渲染。

共同点是：**失效方向都是静默的**。规则不会报错，只是要么永远拦、要么永不拦。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services import contract as contract_service
from app.services.contract_matcher import mentions


# ---------------------------------------------------------------------------
# 1. timeline.order 真的比较顺序
# ---------------------------------------------------------------------------
async def _seed_event(session, pid, *, chapter_no, sort, loop=1, cause=None, summary):
    row = await session.execute(
        text(
            "INSERT INTO timeline_events "
            "(project_id, chapter_no, story_time_sort, loop_iteration, "
            " cause_event_id, summary) "
            "VALUES (:pid, :no, :sort, :loop, :cause, :summary) RETURNING id"
        ),
        {
            "pid": pid,
            "no": chapter_no,
            "sort": sort,
            "loop": loop,
            "cause": cause,
            "summary": summary,
        },
    )
    return str(row.scalar_one())


@pytest.mark.asyncio
async def test_timeline_order_only_flags_a_cause_that_comes_later(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        chapter_no = await session.scalar(
            text("SELECT chapter_no FROM chapters WHERE id = :cid"), {"cid": cid}
        )
        first = await _seed_event(
            session, pid, chapter_no=chapter_no, sort=100, summary="钟声第一次响起"
        )
        # 正常因果：起因在 100，结果在 200
        await _seed_event(
            session,
            pid,
            chapter_no=chapter_no,
            sort=200,
            cause=first,
            summary="林昭循声上楼",
        )
        # 倒置因果：起因在 900，结果在 300
        late_cause = await _seed_event(
            session, pid, chapter_no=chapter_no, sort=900, summary="老周说出真相"
        )
        broken = await _seed_event(
            session,
            pid,
            chapter_no=chapter_no,
            sort=300,
            cause=late_cause,
            summary="林昭因此崩溃",
        )
        await session.commit()

        gate = await contract_service.evaluate_gate(
            session,
            pid,
            cid,
            clauses=[
                {
                    "id": "c.timeline",
                    "tier": "hard",
                    "rule_key": "timeline.order",
                    "confirmation": "confirmed",
                }
            ],
        )

    flagged = {violation["event_id"] for violation in gate["violations"]}
    assert flagged == {broken}, "只该拦倒置的那一条；正常因果被拦说明根本没比较顺序"


@pytest.mark.asyncio
async def test_timeline_order_says_nothing_when_sort_is_missing(
    client, project, session_factory
):
    """没有排序值 = 判不了，不是判错了。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        chapter_no = await session.scalar(
            text("SELECT chapter_no FROM chapters WHERE id = :cid"), {"cid": cid}
        )
        cause = await _seed_event(
            session, pid, chapter_no=chapter_no, sort=None, summary="起因未标时间"
        )
        await _seed_event(
            session,
            pid,
            chapter_no=chapter_no,
            sort=500,
            cause=cause,
            summary="结果有明确时间",
        )
        await session.commit()

        gate = await contract_service.evaluate_gate(
            session,
            pid,
            cid,
            clauses=[
                {
                    "id": "c.timeline",
                    "tier": "hard",
                    "rule_key": "timeline.order",
                    "confirmation": "confirmed",
                }
            ],
        )

    assert gate["violations"] == []


# ---------------------------------------------------------------------------
# 2. entities.exit 默认生效
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_entities_exit_fires_without_the_optional_window(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        dead = await session.scalar(
            text(
                "SELECT id FROM characters WHERE project_id = :pid "
                "AND role <> 'protagonist' ORDER BY created_at LIMIT 1"
            ),
            {"pid": pid},
        )
        await session.execute(
            text("UPDATE characters SET status = 'dead' WHERE id = :id"), {"id": dead}
        )
        await session.execute(
            text(
                "UPDATE scenes SET pov_character = :c "
                "WHERE project_id = :pid AND chapter_id = :cid"
            ),
            {"c": dead, "pid": pid, "cid": cid},
        )
        await session.commit()

        gate = await contract_service.evaluate_gate(
            session,
            pid,
            cid,
            clauses=[
                {
                    "id": "c.exit",
                    "tier": "hard",
                    "rule_key": "entities.exit",
                    "confirmation": "confirmed",
                }
            ],
        )

    assert {v["rule_key"] for v in gate["violations"]} == {"entities.exit"}


@pytest.mark.asyncio
async def test_entities_exit_stops_applying_after_the_return_chapter(
    client, project, session_factory
):
    """`returns_after_chapter=N` = 这个人第 N 章之后回来了。

    缺席窗口内（chapter_no ≤ N）仍该拦——死了的人不能当 POV；过了 N 就不再拦，
    因为他确实回来了。这条参数只负责关掉规则，不负责豁免。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        dead = await session.scalar(
            text(
                "SELECT id FROM characters WHERE project_id = :pid "
                "AND role <> 'protagonist' ORDER BY created_at LIMIT 1"
            ),
            {"pid": pid},
        )
        await session.execute(
            text("UPDATE characters SET status = 'missing' WHERE id = :id"), {"id": dead}
        )
        await session.execute(
            text(
                "UPDATE scenes SET pov_character = :c "
                "WHERE project_id = :pid AND chapter_id = :cid"
            ),
            {"c": dead, "pid": pid, "cid": cid},
        )
        await session.commit()

        gate = await contract_service.evaluate_gate(
            session,
            pid,
            cid,
            clauses=[
                {
                    "id": "c.exit",
                    "tier": "hard",
                    "rule_key": "entities.exit",
                    # 第 0 章之后就回来了 —— 当前章已经在那之后，规则不再适用。
                    "params": {"returns_after_chapter": 0},
                    "confirmation": "confirmed",
                }
            ],
        )

    assert gate["violations"] == []


# ---------------------------------------------------------------------------
# 3. knowledge.permission 不比长度、比字面
# ---------------------------------------------------------------------------
def test_mentions_ignores_similar_length_but_unrelated_text():
    secret = "陈默知道如何让钟声停止"
    # 长度完全相当、但内容无关：早先的「短语长度/整段长度」判据会在这里命中。
    assert mentions("林昭在钟楼听见钟声停下", secret, "bell_can_stop") is False


def test_mentions_still_catches_literal_and_paraphrased_restatement():
    secret = "陈默知道如何让钟声停止"
    assert mentions("他说陈默知道如何让钟声停止", secret, "bell_can_stop") is True
    # 键名逐字出现也算说出口
    assert mentions("bell_can_stop", secret, "bell_can_stop") is True
