from __future__ import annotations

import pytest
from sqlalchemy import text

from app.schemas.contracts import DeltaDraft, DeltaItemIn
from app.services.state.replay import reconcile, replay_as_of
from app.services.state.rollback import execute_rollback, preview_rollback
from app.services.state.service import commit_delta

USER = "00000000-0000-0000-0000-000000000001"


async def commit(session_factory, project, items, *, key, expected, summary="replay test"):
    async with session_factory() as session:
        return await commit_delta(
            session,
            project["project"]["id"],
            DeltaDraft(
                source="user_custom",
                chapter_id=project["chapter_id"],
                scene_id=project["scene_id"],
                summary=summary,
                items=[DeltaItemIn(**item, seq=i + 1) for i, item in enumerate(items)],
            ),
            user_id=USER,
            expected_state_version=expected,
            idempotency_key=key,
        )


@pytest.mark.asyncio
async def test_replay_versions_and_rollback(project, session_factory):
    pid = project["project"]["id"]
    char_id = project["character_ids"]["林昭"]
    thread_id = project["thread_ids"]["第十三声钟"]

    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "thread",
                "entity_id": thread_id,
                "field": "progress",
                "to_value": 0.2,
            }
        ],
        key="r1",
        expected=0,
    )
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": char_id,
                "field": "emotion",
                "to_value": "坚定",
            }
        ],
        key="r2",
        expected=1,
    )
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "thread",
                "entity_id": thread_id,
                "field": "progress",
                "to_value": 0.35,
            }
        ],
        key="r3",
        expected=2,
    )

    async with session_factory() as session:
        v1 = await replay_as_of(session, pid, 1)
        main_v1 = next(t for t in v1["threads"] if str(t["id"]) == thread_id)
        assert float(main_v1["progress"]) == 0.2
        assert v1["characters"][0]["emotion"] == "警惕"

        v2 = await replay_as_of(session, pid, 2)
        assert v2["characters"][0]["emotion"] == "坚定"

        v3 = await replay_as_of(session, pid, 3)
        assert float(next(t for t in v3["threads"] if str(t["id"]) == thread_id)["progress"]) == 0.35

        report = await reconcile(session, pid)
        assert report.diffs == []

        preview = await preview_rollback(session, pid, 1)
        assert preview.deltas_to_supersede == 2
        assert preview.chapters_invalidated == [1]

    async with session_factory() as session:
        result = await execute_rollback(
            session, pid, 1, user_id=USER, note="test rollback"
        )
    assert result.new_branch_no == 2
    assert result.state_version == 1
    rolled_back_threads = {
        str(t["id"]): t for t in result.state.threads
    }
    assert float(rolled_back_threads[thread_id]["progress"]) == 0.2
    assert result.state.characters[0]["emotion"] == "警惕"

    async with session_factory() as session:
        project_row = (
            await session.execute(
                text("SELECT state_version, current_branch FROM projects WHERE id = :pid"),
                {"pid": pid},
            )
        ).mappings().one()
        assert project_row["state_version"] == 1
        assert project_row["current_branch"] == 2

        statuses = (
            await session.execute(
                text(
                    "SELECT status FROM state_deltas WHERE project_id = :pid "
                    "ORDER BY state_version"
                ),
                {"pid": pid},
            )
        ).scalars().all()
        assert statuses == ["committed", "superseded", "superseded"]

        report = await reconcile(session, pid)
        assert report.diffs == []

        # The abandoned branch stays readable for audit/history.
        old = await replay_as_of(session, pid, 3, branch_no=1)
        assert float(next(t for t in old["threads"] if str(t["id"]) == thread_id)["progress"]) == 0.35

        chapter_status = (
            await session.execute(
                text("SELECT status FROM chapters WHERE id = :cid"),
                {"cid": project["chapter_id"]},
            )
        ).scalar_one()
        assert chapter_status == "invalidated"

    # A new commit continues on the new branch at the next local version.
    result = await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": char_id,
                "field": "current_goal",
                "to_value": "回到钟楼底层",
            }
        ],
        key="after-rollback",
        expected=1,
    )
    assert result.state_version == 2

    async with session_factory() as session:
        branch = (
            await session.execute(
                text(
                    "SELECT branch_no FROM state_deltas WHERE id = :did"
                ),
                {"did": str(result.delta_id)},
            )
        ).scalar_one()
        assert branch == 2
        report = await reconcile(session, pid)
        assert report.diffs == []


@pytest.mark.asyncio
async def test_rollback_rejects_invalid_target(project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        from app.core.errors import HardValidationFailed

        with pytest.raises(HardValidationFailed):
            await preview_rollback(session, pid, 0)
