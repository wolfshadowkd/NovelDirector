"""Regression tests for the state-kernel invariants.

Each test here corresponds to a defect found during the design/code review:
projection and replay must agree, a rollback may never leave the branch's
history, and derived render/review artefacts must stay bounded.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.errors import HardValidationFailed
from app.schemas.contracts import DeltaDraft, DeltaItemIn
from app.services import fake_llm
from app.services.state.replay import reconcile, replay_branch
from app.services.state.rollback import execute_rollback, preview_rollback
from app.services.state.service import commit_delta

USER = "00000000-0000-0000-0000-000000000001"


def draft(project: dict, items: list[dict], summary: str = "integrity test") -> DeltaDraft:
    return DeltaDraft(
        source="user_custom",
        chapter_id=project["chapter_id"],
        scene_id=project["scene_id"],
        summary=summary,
        items=[DeltaItemIn(**item, seq=index + 1) for index, item in enumerate(items)],
    )


async def commit(session_factory, project, items, *, key, expected, summary="integrity test"):
    async with session_factory() as session:
        return await commit_delta(
            session,
            project["project"]["id"],
            draft(project, items, summary),
            user_id=USER,
            expected_state_version=expected,
            idempotency_key=key,
        )


@pytest.mark.asyncio
async def test_item_quantity_projection_matches_replay(project, session_factory):
    """A `use` without an explicit quantity must subtract one unit on both paths."""
    pid = project["project"]["id"]
    holding_id = project["item_holding_id"]

    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "item_holding",
                "entity_id": holding_id,
                "field": "gain",
                "to_value": {"quantity": 2},
            }
        ],
        key="qty-gain",
        expected=0,
    )
    # Legacy-style payload: no `quantity` at all.
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "item_holding",
                "entity_id": holding_id,
                "field": "use",
                "to_value": {},
            }
        ],
        key="qty-use",
        expected=1,
    )

    async with session_factory() as session:
        quantity = (
            await session.execute(
                text("SELECT quantity FROM item_holdings WHERE id = :hid"),
                {"hid": holding_id},
            )
        ).scalar_one()
        assert quantity == 2
        report = await reconcile(session, pid)
        assert report.diffs == [], report.diffs


@pytest.mark.asyncio
async def test_item_quantity_delta_must_be_positive(project, session_factory):
    with pytest.raises(HardValidationFailed, match="quantity delta is invalid"):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "item_holding",
                    "entity_id": project["item_holding_id"],
                    "field": "use",
                    "to_value": {"quantity": 0},
                }
            ],
            key="qty-zero",
            expected=0,
        )


@pytest.mark.asyncio
async def test_rollback_below_fork_point_is_rejected(project, session_factory):
    """Branch #2 forks at v1: replaying v0 on it is impossible and must 422."""
    pid = project["project"]["id"]
    char_id = project["character_ids"]["林昭"]

    for index, emotion in enumerate(["冷静", "坚定", "疲惫"]):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "character",
                    "entity_id": char_id,
                    "field": "emotion",
                    "to_value": emotion,
                }
            ],
            key=f"fork-{index}",
            expected=index,
        )

    async with session_factory() as session:
        await execute_rollback(session, pid, 1, user_id=USER, note="fork at v1")

    await commit(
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
        key="fork-after",
        expected=1,
    )

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed, match="fork point"):
            await preview_rollback(session, pid, 0)
        with pytest.raises(HardValidationFailed, match="refusing to replay"):
            await replay_branch(session, pid, branch_no=2, target_version=0)


@pytest.mark.asyncio
async def test_rollback_to_fork_keeps_runtime_state(project, session_factory):
    """Rolling back to the fork point must not wipe characters/knowledge/timeline."""
    pid = project["project"]["id"]
    char_id = project["character_ids"]["林昭"]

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
        key="keep-1",
        expected=0,
    )
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "knowledge",
                "entity_id": char_id,
                "field": "add",
                "to_value": {"fact_key": "saw_the_clock", "fact": "钟楼停在十一点五十九分"},
            }
        ],
        key="keep-2",
        expected=1,
    )

    async with session_factory() as session:
        await execute_rollback(session, pid, 1, user_id=USER, note="back to v1")

    async with session_factory() as session:
        characters = (
            await session.execute(
                text("SELECT count(*) FROM characters WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()
        knowledge = (
            await session.execute(
                text("SELECT count(*) FROM character_knowledge WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()
        assert characters == 4
        assert knowledge >= 5
        report = await reconcile(session, pid)
        assert report.diffs == [], report.diffs


@pytest.mark.asyncio
async def test_goal_progress_downward_reconciles(project, session_factory):
    """A goal that hits 100 and is corrected to 40 must not stay `achieved`."""
    pid = project["project"]["id"]
    async with session_factory() as session:
        goal_id = (
            await session.execute(
                text("SELECT goal_id FROM chapters WHERE id = :cid"),
                {"cid": project["chapter_id"]},
            )
        ).scalar_one()
    assert goal_id

    for index, value in enumerate([100, 40]):
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "goal",
                    "entity_id": str(goal_id),
                    "field": "progress",
                    "to_value": value,
                }
            ],
            key=f"goal-{index}",
            expected=index,
        )

    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT progress, status FROM goals WHERE id = :gid"),
                {"gid": str(goal_id)},
            )
        ).mappings().one()
        assert float(row["progress"]) == 40.0
        assert row["status"] == "active"
        report = await reconcile(session, pid)
        assert report.diffs == [], report.diffs


@pytest.mark.asyncio
async def test_render_spec_accumulates_across_deltas(project, session_factory):
    """A Beat's current spec must still carry the facts of earlier Deltas."""
    pid = project["project"]["id"]

    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": project["character_ids"]["林昭"],
                "field": "emotion",
                "to_value": "坚定",
            }
        ],
        key="spec-1",
        expected=0,
    )
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "thread",
                "entity_id": project["thread_ids"]["第十三声钟"],
                "field": "progress",
                "to_value": 0.3,
            }
        ],
        key="spec-2",
        expected=1,
    )

    async with session_factory() as session:
        specs = (
            await session.execute(
                text(
                    "SELECT beat_id, spec_version, spec FROM beat_render_specs "
                    "WHERE project_id = :pid AND is_current"
                ),
                {"pid": pid},
            )
        ).mappings().all()
        # Every Beat of the chapter gets a spec (the render input contract);
        # the Beat that received both Deltas carries the cumulative facts.
        assert len(specs) == len(project["beat_ids"])
        carrying = [s for s in specs if s["spec"]["facts_to_present"]]
        assert len(carrying) == 1
        assert carrying[0]["spec_version"] == 2
        facts = carrying[0]["spec"]["facts_to_present"]
        assert len(facts) == 2
        assert {fact["entity_type"] for fact in facts} == {"character", "thread"}
        # The documented spec contract also carries the scene framing.
        assert carrying[0]["spec"]["pov"]
        assert carrying[0]["spec"]["location"] == "第十三钟楼"


@pytest.mark.asyncio
async def test_goal_reached_locks_progression(project, session_factory, client):
    """Full must_happen coverage lifts the chapter to goal_reached and locks Director."""
    pid = project["project"]["id"]
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": project["character_ids"]["林昭"],
                "field": "emotion",
                "to_value": "紧绷",
                "reason": "林昭抵达钟楼，看见停摆的指针。",
            },
            {
                "entity_type": "thread",
                "entity_id": project["thread_ids"]["第十三声钟"],
                "field": "progress",
                "to_value": 0.4,
                "reason": "与老周交涉后，主线推进。",
            },
            {
                "entity_type": "knowledge",
                "entity_id": project["character_ids"]["林昭"],
                "field": "add",
                "to_value": {
                    "fact_key": "wall_scratches",
                    "fact": "墙上十三道划痕",
                },
                "reason": "发现墙上的划痕与苏晚的说法一致。",
            },
        ],
        key="goal-reached",
        expected=0,
    )

    async with session_factory() as session:
        goal = (
            await session.execute(
                text(
                    "SELECT g.structural_completion, g.completion_detail, c.status, "
                    "c.goal_reached_at FROM goals g "
                    "JOIN chapters c ON c.goal_id = g.id WHERE c.id = :cid"
                ),
                {"cid": project["chapter_id"]},
            )
        ).mappings().one()
        assert float(goal["structural_completion"]) == 1.0
        assert goal["completion_detail"]["must_happen_coverage"] == 1.0
        assert goal["completion_detail"]["scene_structure"] == 1.0
        assert goal["completion_detail"]["hook_planned"] is True
        assert goal["status"] == "goal_reached"
        assert goal["goal_reached_at"] is not None

    blocked = await client.post(f"/api/projects/{pid}/chapters/{project['chapter_id']}/sessions")
    assert blocked.status_code == 409
    assert "goal is reached" in blocked.json()["error"]["message"]


@pytest.mark.asyncio
async def test_structural_completion_follows_prd_formula(project, session_factory):
    """One of three must_happen promises covered => 0.7/3 + 0.2 + 0.1."""
    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": project["character_ids"]["林昭"],
                "field": "emotion",
                "to_value": "警惕",
                "reason": "林昭抵达钟楼，大门虚掩。",
            }
        ],
        key="structural-partial",
        expected=0,
    )

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT g.structural_completion, g.completion_detail, c.status "
                    "FROM goals g JOIN chapters c ON c.goal_id = g.id WHERE c.id = :cid"
                ),
                {"cid": project["chapter_id"]},
            )
        ).mappings().one()
        assert float(row["structural_completion"]) == 0.533
        assert row["completion_detail"]["must_happen_coverage"] == 0.333
        assert row["status"] == "directing"


@pytest.mark.asyncio
async def test_foreshadow_metrics_use_schema_enum(project, session_factory, client):
    pid = project["project"]["id"]
    async with session_factory() as session:
        foreshadow_id = (
            await session.execute(
                text("SELECT id FROM foreshadows WHERE project_id = :pid LIMIT 1"),
                {"pid": pid},
            )
        ).scalar_one()

    board = (await client.get(f"/api/projects/{pid}/foreshadows/board")).json()
    assert board["metrics"]["resolved_count"] == 0
    assert board["metrics"]["partial_count"] == 0
    assert board["foreshadows"][0]["alert_level"] == "none"

    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "foreshadow",
                "entity_id": str(foreshadow_id),
                "field": "reinforce",
                "to_value": {"chapter_no": 1},
            }
        ],
        key="reinforce",
        expected=0,
    )

    board = (await client.get(f"/api/projects/{pid}/foreshadows/board")).json()
    assert board["metrics"]["resolved_count"] == 0
    assert board["metrics"]["partial_count"] == 1
    assert board["metrics"]["planted_count"] == board["metrics"]["total_foreshadows"] - 1
    reinforced = next(
        f for f in board["foreshadows"] if f["current_state"] == "reinforced"
    )
    assert reinforced["is_overdue"] is False


@pytest.mark.asyncio
async def test_onboarded_project_can_run_director(client, session_factory):
    """Onboarding must produce goals + chapter goal_id so the book is playable."""
    from app.schemas.contracts import OnboardingCompleteRequest
    from app.services.onboarding import complete_onboarding

    plan = {
        "volume_title": "第1卷：破庙",
        "volume_goal": "在追兵手里活下来并查到钟声来源",
        "chapters": [
            {
                "chapter_no": 1,
                "title": "第1章 破庙",
                "goal_text": "躲过第一波追杀",
                "conflict": "黑蛇带人搜庙",
                "hook_text": "没有钟的破庙响起钟声",
                "scenes": [
                    {
                        "seq": 1,
                        "location_name": "城西破庙",
                        "goal_text": "在佛像后躲过搜查",
                        "conflict": "追兵逐间搜查",
                        "summary": "陈九躲进破庙，追兵逼近",
                        "beats": [
                            {"seq": 1, "beat_type": "setup", "summary": "交代陈九的处境"},
                            {"seq": 2, "beat_type": "action", "summary": "黑蛇搜庙"},
                            {"seq": 3, "beat_type": "cliffhanger", "summary": "钟声突然响起"},
                        ],
                    }
                ],
            }
        ],
    }
    payload = OnboardingCompleteRequest(
        title="破庙钟声",
        seed_idea="一个被追杀的少年在破庙里听见不存在的钟声。",
        genre_primary="xuanhuan",
        platform_id="fanqie",
        world_bible={"hidden_truth": "破庙地下埋着初代观星者的尸骨"},
        characters=[
            {
                "name": "陈九",
                "role": "protagonist",
                "core_desire": "活下去",
                "core_fear": "被彻底遗忘",
                "flaw": "多疑",
                "traits": ["谨慎"],
                "speech_style": "短句",
                "initial_level": 1,
            },
            {
                "name": "黑蛇",
                "role": "antagonist",
                "core_desire": "拿回账本",
                "core_fear": "被上面清算",
                "flaw": "急躁",
                "traits": ["狠"],
                "speech_style": "粗声",
                "initial_level": 3,
            },
        ],
        factions=[],
        plan=plan,
        length_preset="rich",
    )

    async with session_factory() as session:
        created = await complete_onboarding(session, USER, payload)
    pid = created["project_id"]
    cid = created["first_chapter_id"]

    async with session_factory() as session:
        project = (
            await session.execute(
                text("SELECT status FROM projects WHERE id = :pid"), {"pid": pid}
            )
        ).mappings().one()
        assert project["status"] == "serializing"

        goal_id = (
            await session.execute(
                text("SELECT goal_id FROM chapters WHERE id = :cid"), {"cid": cid}
            )
        ).scalar_one()
        assert goal_id, "onboarded chapter must be linked to a chapter goal"

        levels = (
            await session.execute(
                text("SELECT level::text, count(*) FROM goals WHERE project_id = :pid "
                     "GROUP BY level"),
                {"pid": pid},
            )
        ).all()
        assert {level for level, _ in levels} == {"book", "volume", "chapter"}

        # FR-ONB-08: 向导第 5 步选的篇幅档位必须落到每一章上
        presets = (
            await session.execute(
                text("SELECT DISTINCT length_preset FROM chapters WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalars().all()
        assert presets == ["rich"]

    session_row = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()
    batch = (
        await client.post(f"/api/projects/{pid}/sessions/{session_row['id']}/options")
    ).json()
    options = batch["options"]
    assert len(options) == 3, batch
    assert all(option["passed_filter"] for option in options)

    chosen = await client.post(
        f"/api/projects/{pid}/sessions/{session_row['id']}/select",
        json={"option_id": options[0]["id"]},
    )
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["state_version"] == 1

    reconcile_report = (
        await client.get(f"/api/projects/{pid}/state/reconcile")
    ).json()
    assert reconcile_report["diffs"] == []


@pytest.mark.asyncio
async def test_rerender_creates_new_chapter_version(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    beat_id = project["beat_ids"][0]

    director_session = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()
    options = (
        await client.post(
            f"/api/projects/{pid}/sessions/{director_session['id']}/options"
        )
    ).json()["options"]
    await client.post(
        f"/api/projects/{pid}/sessions/{director_session['id']}/select",
        json={"option_id": options[0]["id"]},
    )
    await client.post(f"/api/projects/{pid}/sessions/{director_session['id']}/conclude")
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 200

    async with session_factory() as session:
        usage_before = (
            await session.execute(
                text("SELECT count(*) FROM usage_records WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()

    response = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat_id}/rerender",
        json={"style_preference": "more_action"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chapter_version"] == 2
    assert body["chapter_version_id"]

    versions = (await client.get(f"/api/projects/{pid}/chapters/{cid}/versions")).json()
    assert len(versions) == 2
    assert versions[0]["is_current"] is True
    assert versions[0]["id"] == body["chapter_version_id"]
    assert versions[1]["is_current"] is False

    async with session_factory() as session:
        usage_after = (
            await session.execute(
                text("SELECT count(*) FROM usage_records WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()
        # Re-rendering a Beat goes through the gateway, so it is metered.
        assert usage_after > usage_before

    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/review")).status_code == 200
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")).status_code == 200
    blocked = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat_id}/rerender",
        json={"style_preference": "standard"},
    )
    assert blocked.status_code == 409
    assert "finalized" in blocked.json()["error"]["message"]


@pytest.mark.asyncio
async def test_hard_rule_violation_reports_rule_violation(project, session_factory):
    from app.core.errors import RuleViolation

    async with session_factory() as session:
        foreshadow_id = (
            await session.execute(
                text(
                    "SELECT id FROM foreshadows WHERE project_id = :pid "
                    "ORDER BY reveal_window_start LIMIT 1"
                ),
                {"pid": project["project"]["id"]},
            )
        ).scalar_one()

    with pytest.raises(RuleViolation) as excinfo:
        await commit(
            session_factory,
            project,
            [
                {
                    "entity_type": "foreshadow",
                    "entity_id": str(foreshadow_id),
                    "field": "reveal",
                    "to_value": {"chapter_no": 1},
                }
            ],
            key="early-reveal",
            expected=0,
        )
    assert excinfo.value.code == "RULE_VIOLATION"
    assert excinfo.value.details["violations"][0]["rule"] == "foreshadow_window"


@pytest.mark.asyncio
async def test_action_contract_violations_use_specific_rules(project, session_factory):
    from app.services.state.rules import validate_action_contract

    async with session_factory() as session:
        violations = await validate_action_contract(
            session,
            project["project"]["id"],
            {
                "actors": [],
                "required_knowledge": [],
                "referenced_threads": [],
                "target_entities": [{"type": "ghost", "id": "00000000-0000-0000-0000-000000000000"}],
                "rule_refs": ["not_a_real_rule"],
            },
        )
    rules = {violation["rule"] for violation in violations}
    assert "entity_ref" in rules
    assert "contract" in rules
    assert "character_alive" not in rules


@pytest.mark.asyncio
async def test_review_issues_are_inserted_exactly_once(
    client, project, session_factory, monkeypatch
):
    """The review issue loop must terminate and insert one row per issue."""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    director_session = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()
    options = (
        await client.post(
            f"/api/projects/{pid}/sessions/{director_session['id']}/options"
        )
    ).json()["options"]
    select = await client.post(
        f"/api/projects/{pid}/sessions/{director_session['id']}/select",
        json={"option_id": options[0]["id"]},
    )
    assert select.status_code == 200, select.text
    await client.post(f"/api/projects/{pid}/sessions/{director_session['id']}/conclude")
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 200

    original = fake_llm.review_scores

    def low_scores(content: str, beat_types: list[str]):
        data = original(content, beat_types)
        data["dimensions"]["water"] = 40.0
        data["dimensions"]["hook"] = 5.0
        return data

    monkeypatch.setattr(fake_llm, "review_scores", low_scores)

    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["issues"]) == 2
    assert {issue["dimension"] for issue in body["issues"]} == {"water", "hook"}

    async with session_factory() as session:
        stored = (
            await session.execute(
                text("SELECT count(*) FROM review_issues WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).scalar_one()
        assert stored == 2


@pytest.mark.asyncio
async def test_scene_without_outcome_still_counts_as_advanced(project, session_factory, client):
    """回归：onboarding 建的场景 `outcome` 是 NULL，且没有代码会回填它。

    旧公式只看 `scenes.outcome`，于是这类章节 scene_structure 恒为 0、完成度上限
    只有 0.8 < 闸门阈值 0.9，作者推进多少轮都进不了渲染条件（2026-10-31）。
    现在「场景的 beat 上落了已提交 delta」也算推进到位。
    """
    async with session_factory() as session:
        await session.execute(
            text("UPDATE scenes SET outcome = NULL WHERE chapter_id = :cid"),
            {"cid": project["chapter_id"]},
        )
        await session.commit()

    await commit(
        session_factory,
        project,
        [
            {
                "entity_type": "character",
                "entity_id": project["character_ids"]["林昭"],
                "field": "emotion",
                "to_value": "警惕",
                "reason": "林昭抵达钟楼，大门虚掩。",
            }
        ],
        key="scene-no-outcome",
        expected=0,
    )

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT g.completion_detail FROM goals g "
                    "JOIN chapters c ON c.goal_id = g.id WHERE c.id = :cid"
                ),
                {"cid": project["chapter_id"]},
            )
        ).scalar_one()
    assert row["scene_structure"] == 1.0


@pytest.mark.asyncio
async def test_chapter_list_exposes_goal_fields(project, client):
    """章节列表必须带上目标字段，否则导演台左栏永远是 0% / 0-0。"""
    pid = project["project"]["id"]
    res = await client.get(f"/api/projects/{pid}/chapters")
    assert res.status_code == 200
    chapter = next(c for c in res.json() if c["id"] == project["chapter_id"])
    assert chapter["goal_title"]
    assert chapter["goal_description"]
    assert chapter["must_happen"]
    assert chapter["structural_completion"] is not None
    # 还没推进过的章节 completion_detail 是 null，字段本身必须在返回体里。
    assert "completion_detail" in chapter
