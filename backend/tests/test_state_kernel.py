from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.errors import (
    HardValidationFailed,
    IdempotencyMismatch,
    StateDrift,
    VersionConflict,
)
from app.schemas.contracts import DeltaDraft, DeltaItemIn
from app.services.state.replay import reconcile
from app.services.state.service import commit_delta

USER = "00000000-0000-0000-0000-000000000001"


def make_draft(project: dict, items: list[dict], summary: str = "test delta") -> DeltaDraft:
    return DeltaDraft(
        source="user_custom",
        chapter_id=project["chapter_id"],
        scene_id=project["scene_id"],
        summary=summary,
        items=[DeltaItemIn(**item, seq=index + 1) for index, item in enumerate(items)],
    )


async def commit(session_factory, project, items, *, key, expected=0, summary="test delta"):
    async with session_factory() as session:
        return await commit_delta(
            session,
            project["project"]["id"],
            make_draft(project, items, summary),
            user_id=USER,
            expected_state_version=expected,
            idempotency_key=key,
        )


@pytest.mark.asyncio
async def test_bootstrap_state_and_baseline(project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        state = (
            await session.execute(
                text("SELECT state_version, current_branch FROM projects WHERE id = :pid"),
                {"pid": pid},
            )
        ).mappings().one()
        assert state["state_version"] == 0
        assert state["current_branch"] == 1
        snapshots = (
            await session.execute(
                text(
                    "SELECT kind, state_version FROM state_snapshots WHERE project_id = :pid"
                ),
                {"pid": pid},
            )
        ).mappings().all()
        assert [(s["kind"], s["state_version"]) for s in snapshots] == [("baseline", 0)]
        report = await reconcile(session, pid)
        assert report.diffs == []
    assert len(project["character_ids"]) == 4


@pytest.mark.asyncio
async def test_commit_projects_state_and_derives_spec(project, session_factory):
    pid = project["project"]["id"]
    char_id = project["character_ids"]["林昭"]
    thread_id = project["thread_ids"]["第十三声钟"]
    result = await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": char_id,
                "field": "emotion",
                "to_value": "坚定",
            },
            {
                "entity_type": "thread",
                "entity_id": thread_id,
                "field": "progress",
                "to_value": 0.25,
            },
        ],
        key="k-project",
    )
    assert result.state_version == 1
    assert result.idempotent_replay is False
    assert len(result.spec_ids) == 1

    async with session_factory() as session:
        state = (
            await session.execute(
                text(
                    "SELECT c.emotion, t.progress FROM characters c, plot_threads t "
                    "WHERE c.id = :cid AND t.id = :tid"
                ),
                {"cid": char_id, "tid": thread_id},
            )
        ).mappings().one()
        assert state["emotion"] == "坚定"
        assert float(state["progress"]) == 0.25

        items = (
            await session.execute(
                text(
                    "SELECT presentation_state FROM delta_items WHERE project_id = :pid"
                ),
                {"pid": pid},
            )
        ).scalars().all()
        assert items == ["assigned", "assigned"]

        primaries = (
            await session.execute(
                text(
                    "SELECT count(*) FROM beat_delta_items "
                    "WHERE project_id = :pid AND is_primary AND mode = 'enact'"
                ),
                {"pid": pid},
            )
        ).scalar_one()
        assert primaries == 2

        report = await reconcile(session, pid)
        assert report.diffs == []


@pytest.mark.asyncio
async def test_idempotent_replay(project, session_factory):
    items = [
        {
            "entity_type": "character",
            "entity_id": project["character_ids"]["林昭"],
            "field": "emotion",
            "to_value": "冷静",
        }
    ]
    first = await commit(session_factory, project, items, key="same-key")
    second = await commit(session_factory, project, items, key="same-key")
    assert first.delta_id == second.delta_id
    assert second.idempotent_replay is True
    assert second.state_version == 1

    changed = [
        {
            "entity_type": "character",
            "entity_id": project["character_ids"]["林昭"],
            "field": "emotion",
            "to_value": "愤怒",
        }
    ]
    with pytest.raises(IdempotencyMismatch):
        await commit(session_factory, project, changed, key="same-key")


@pytest.mark.asyncio
async def test_version_conflict(project, session_factory):
    items = [
        {
            "entity_type": "character",
            "entity_id": project["character_ids"]["林昭"],
            "field": "emotion",
            "to_value": "冷静",
        }
    ]
    await commit(session_factory, project, items, key="v1", expected=0)
    with pytest.raises(VersionConflict):
        await commit(session_factory, project, items, key="v2", expected=0)


@pytest.mark.asyncio
async def test_shape_rejection_leaves_no_partial_state(project, session_factory):
    pid = project["project"]["id"]
    with pytest.raises(HardValidationFailed):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "character",
                    "entity_id": project["character_ids"]["林昭"],
                    "field": "not_a_field",
                    "to_value": 1,
                }
            ],
            key="bad-field",
        )
    async with session_factory() as session:
        version = (
            await session.execute(
                text("SELECT state_version FROM projects WHERE id = :pid"), {"pid": pid}
            )
        ).scalar_one()
        deltas = (
            await session.execute(
                text("SELECT count(*) FROM state_deltas WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()
        assert version == 0
        assert deltas == 0


@pytest.mark.asyncio
async def test_knowledge_add_requires_a_character(project, session_factory):
    with pytest.raises(HardValidationFailed, match="requires entity_id"):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "knowledge",
                    "field": "add",
                    "to_value": {"fact_key": "orphan_fact", "fact": "no owner"},
                }
            ],
            key="k-knowledge-no-owner",
        )


@pytest.mark.asyncio
async def test_cross_project_entity_rejected(client, project, session_factory):
    response = await client.post(
        "/api/projects",
        json={
            "title": "另一个项目",
            "seed_idea": "另一个故事。",
            "genre_primary": "xuanhuan",
            "platform_id": "fanqie",
        },
    )
    assert response.status_code == 201
    other = response.json()
    with pytest.raises(HardValidationFailed):
        await commit(
            session_factory,
            other,
            [
                {
                    "entity_type": "character",
                    "entity_id": project["character_ids"]["林昭"],
                    "field": "emotion",
                    "to_value": "冷静",
                }
            ],
            key="cross-project",
        )


@pytest.mark.asyncio
async def test_cas_drift_rolls_back_transaction(project, session_factory):
    pid = project["project"]["id"]
    with pytest.raises(StateDrift):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "character",
                    "entity_id": project["character_ids"]["林昭"],
                    "field": "emotion",
                    "from_value": "这是一个错误的旧值",
                    "to_value": "冷静",
                }
            ],
            key="drift",
        )
    async with session_factory() as session:
        version = (
            await session.execute(
                text("SELECT state_version FROM projects WHERE id = :pid"), {"pid": pid}
            )
        ).scalar_one()
        deltas = (
            await session.execute(
                text("SELECT count(*) FROM state_deltas WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()
        assert version == 0
        assert deltas == 0


@pytest.mark.asyncio
async def test_offstage_item_is_not_assigned_to_a_beat(project, session_factory):
    result = await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": project["character_ids"]["苏晚"],
                "field": "emotion",
                "to_value": "疲惫",
                "presentation_requirement": "offstage",
            }
        ],
        key="offstage",
    )
    assert result.spec_ids == []
    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT presentation_state FROM delta_items "
                    "WHERE project_id = :pid AND entity_type = 'character'"
                ),
                {"pid": project["project"]["id"]},
            )
        ).scalar_one()
        assert row == "offstage"


@pytest.mark.asyncio
async def test_scalar_to_value_is_tolerated_for_text_fields(project, session_factory):
    """回归：模型把 foreshadow/truth_fragment 的 to_value 写成一段文本是常态。

    投影层只需要读取「可选参数」（chapter_no / level），标量必须被容忍；
    早先 `dict(to_value or {})` 会按字符解包字符串，抛
    `ValueError: dictionary update sequence element #0 has length 1`，
    表现为作者点「确认推进此步」时 500（2026-10-30）。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        foreshadow_id = (
            await session.execute(
                text("SELECT id FROM foreshadows WHERE project_id = :pid LIMIT 1"),
                {"pid": pid},
            )
        ).scalar_one()

    result = await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "foreshadow",
                "entity_id": str(foreshadow_id),
                "field": "reinforce",
                "from_value": "planted",
                "to_value": "钟楼墙上的划痕会在主角逆跳时多出一道",
            }
        ],
        key="scalar-to-value",
    )
    assert result.state_version == 1

    async with session_factory() as session:
        state = (
            await session.execute(
                text("SELECT state FROM foreshadows WHERE id = :fid"),
                {"fid": foreshadow_id},
            )
        ).scalar_one()
    assert state == "reinforced"


@pytest.mark.asyncio
async def test_scalar_to_value_for_structured_field_fails_as_hard_validation(
    project, session_factory
):
    """需要对象形态的字段（knowledge 要 fact_key）仍应硬校验失败，而不是 500。"""
    with pytest.raises(HardValidationFailed):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "knowledge",
                    "entity_id": project["character_ids"]["苏晚"],
                    "field": "add",
                    "to_value": "苏晚知道钟楼会在午夜逆跳",
                }
            ],
            key="scalar-to-value-knowledge",
        )
