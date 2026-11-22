"""叙事状态必须能由「全量历史」重建，而不是「最近 12 条」。

早先 `runtime._review_rows` 写死 `LIMIT 12`：长篇写到第 13 章，叙事状态的
`pacing` 就被静默截断，而校验和是拿这份截断后的投影算的。也就是说
「状态可由事件重建」在第 12 章之后悄悄降级成「可由最近 12 条重建」，
而且没有任何地方会报错——直到有人拿旧快照重算，发现校验和对不上。

修法是按章去重：行数上限变成章节数，同一章只保留最新一轮评审。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from app.services.runtime import _review_rows, runtime_inputs


async def _seed_reviews(session, project_id: str, chapter_id: str, rounds: int) -> None:
    version_id = str(uuid.uuid4())
    await session.execute(
        text(
            """
            INSERT INTO chapter_versions
                (id, chapter_id, project_id, version, content, word_count,
                 state_version)
            VALUES (:id, :cid, :pid, 1, '正文', 2, 0)
            """
        ),
        {"id": version_id, "cid": chapter_id, "pid": project_id},
    )
    for round_no in range(1, rounds + 1):
        await session.execute(
            text(
                """
                INSERT INTO review_reports
                    (project_id, chapter_id, chapter_version_id, round, dimensions)
                VALUES (:pid, :cid, :vid, :round, CAST(:dims AS JSONB))
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "vid": version_id,
                "round": round_no,
                "dims": json.dumps({"pacing": 7.0}),
            },
        )


@pytest.mark.asyncio
async def test_review_rows_keep_one_row_per_chapter(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        await _seed_reviews(session, pid, cid, rounds=15)
        await session.commit()
        rows = await _review_rows(session, pid)

    # 旧实现（LIMIT 12）在这里返回 12 行，且全是同一章的不同轮次
    assert len(rows) == 1
    assert rows[0]["round"] == 15, "同一章只保留最新一轮"


@pytest.mark.asyncio
async def test_narrative_pacing_is_not_truncated(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        await _seed_reviews(session, pid, cid, rounds=15)
        await session.commit()
        inputs = await runtime_inputs(session, pid)

    pacing = inputs["narrative"]["pacing"]
    assert len(pacing) == 1
    assert pacing[0]["round"] == 15
    assert inputs["narrative"]["meta"]["narrative_reducer_version"] >= 2
