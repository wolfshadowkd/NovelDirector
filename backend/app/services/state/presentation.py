"""Presentation layer: BeatRenderSpec derivation and Beat assignment.

PRD 7.6 splits the narrative contract into three layers. This module owns the
third one: after a Delta is committed, every item with `must_present = true`
is assigned to a Beat, and each Beat gets a *cumulative* spec containing every
fact it still has to present in this chapter.

`must_present` is a boolean, not a three-state enum (文档 v2.0 §6.7): `true`
means "there is exactly one place in the prose where this fact is enacted",
`false` means "behind-the-scenes fact, it may never surface". The *how* of a
presentation lives in `beat_delta_items.mode`, which is the single record of an
assignment; `delta_items` itself stays append-only and is never updated by this
module.

The spec is cumulative on purpose. `beat_render_specs` is documented as "the
only input contract for rendering a Beat" (schema comment), and a chapter is
rendered beat-by-beat only once. If each Delta overwrote the spec with just its
own facts, the facts committed by earlier Deltas would silently disappear from
the render input.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps

# PRD guardrail: a transition Beat exists to carry atmosphere / a bridge between
# two state-changing Beats. It must never carry facts, which is why its spec is
# authored once with `facts_to_present: []` and never rebuilt from the Delta log.
TRANSITION_BEAT_TYPE = "transition"
TRANSITION_FOCUS = "atmosphere_transition"


def transition_spec(
    *,
    summary: str | None,
    beat_id: str | None = None,
    chapter_id: str | None = None,
    scene_id: str | None = None,
) -> dict[str, Any]:
    """The only legal spec body for a `beat_type='transition'` Beat.

    Both `create_transition_beat` and the spec-rebuild path go through here so
    the two can never disagree about what a transition Beat looks like.
    """
    return {
        "beat_id": beat_id,
        "chapter_id": chapter_id,
        "scene_id": scene_id,
        "facts_to_present": [],
        "prohibited_facts": [],
        "focus": TRANSITION_FOCUS,
        "delta_summary": summary,
    }


async def _presentation_beat(
    session: AsyncSession, project_id: str, chapter: dict[str, Any]
) -> dict[str, Any]:
    """Pick the Beat that carries this Delta's facts.

    MVP policy (PRD 7.6 allows it explicitly): a Delta's enact items are placed
    on the last Beat of the chapter's scene — "状态生效时点与呈现时点解耦，其主
    呈现 Beat 可以排在本场靠后位置". When the Delta carries no scene, the first
    Beat of the chapter is used.

    Transition Beats are excluded in both branches. They are appended at the end
    of a scene (chapter-wide `seq + 1`), so "the last Beat of the scene" would
    otherwise select exactly the one Beat that is forbidden to carry facts.
    """
    beat = None
    if chapter.get("scene_id"):
        # Scene-scoped and strict: a state change must be presented inside the
        # scene where it happens, so a scene holding only transition Beats is a
        # planning error rather than a reason to fall back to another scene.
        beat = await fetch_one(
            session,
            "SELECT id, scene_id, beat_type FROM beats "
            "WHERE project_id = :pid AND scene_id = :sid AND beat_type <> :transition "
            "ORDER BY seq DESC LIMIT 1",
            pid=project_id,
            sid=str(chapter["scene_id"]),
            transition=TRANSITION_BEAT_TYPE,
        )
    else:
        beat = await fetch_one(
            session,
            "SELECT id, scene_id, beat_type FROM beats "
            "WHERE project_id = :pid AND chapter_id = :cid AND beat_type <> :transition "
            "ORDER BY seq ASC LIMIT 1",
            pid=project_id,
            cid=str(chapter["id"]),
            transition=TRANSITION_BEAT_TYPE,
        )
    if not beat:
        raise HardValidationFailed(
            "chapter has no non-transition Beat to present the Delta on",
            details={"chapter_id": str(chapter["id"])},
        )
    return beat


async def _beat_facts(
    session: AsyncSession, project_id: str, beat_id: str, branch_no: int
) -> list[dict[str, Any]]:
    """Every fact still owed by this Beat, across all committed Deltas.

    "Owed" is exactly "assigned to this Beat with a mode that reaches the page":
    `enact` / `mention` / `consequence` all have to appear in the prose in some
    form, `offstage` by definition does not. The mode is read from the
    assignment row (`beat_delta_items`), never from `delta_items`, so a Beat
    cannot end up with a fact whose stated mode contradicts how it was assigned.
    """
    rows = await fetch_all(
        session,
        """
        SELECT i.id AS delta_item_id, i.entity_type, i.entity_id, i.field,
               i.from_value, i.to_value, i.reason, i.must_present,
               bdi.mode AS presentation_mode,
               d.id AS delta_id, d.seq AS delta_seq
        FROM delta_items i
        JOIN state_deltas d ON d.id = i.delta_id
        JOIN beat_delta_items bdi ON bdi.delta_item_id = i.id
        WHERE bdi.beat_id = :bid
          AND d.project_id = :pid
          AND d.branch_no = :branch
          AND d.status = 'committed'
          AND bdi.mode <> 'offstage'
        ORDER BY d.seq, i.seq
        """,
        pid=project_id,
        bid=beat_id,
        branch=branch_no,
    )
    return [
        {
            # 带上明细 id：脚本卡要让作者按 id 调呈现顺序（FR-DIR-12）。
            "delta_item_id": str(row["delta_item_id"]),
            "entity_type": row["entity_type"],
            "entity_id": str(row["entity_id"]) if row["entity_id"] else None,
            "field": row["field"],
            "from_value": row["from_value"],
            "to_value": row["to_value"],
            "reason": row["reason"],
            "mode": row["presentation_mode"],
        }
        for row in rows
    ]


async def _write_spec(
    session: AsyncSession,
    project_id: str,
    chapter: dict[str, Any],
    beat: dict[str, Any],
    facts: list[dict[str, Any]],
    *,
    state_version: int,
    delta_id: str | None,
) -> tuple[str, bool]:
    """Insert a new spec version for the Beat. Returns (spec_id, created)."""
    scene = None
    if beat.get("scene_id"):
        scene = await fetch_one(
            session,
            "SELECT pov_character, location_name, conflict, outcome FROM scenes "
            "WHERE project_id = :pid AND id = :sid",
            pid=project_id,
            sid=str(beat["scene_id"]),
        )

    previous = await fetch_one(
        session,
        "SELECT id, spec FROM beat_render_specs "
        "WHERE project_id = :pid AND beat_id = :bid AND is_current",
        pid=project_id,
        bid=str(beat["id"]),
    )
    if previous and (previous.get("spec") or {}).get("facts_to_present") == facts:
        # Nothing changed for this Beat: keep the current version rather than
        # bumping spec_version on every commit.
        return str(previous["id"]), False

    max_spec = await fetch_one(
        session,
        "SELECT COALESCE(MAX(spec_version), 0) AS version FROM beat_render_specs "
        "WHERE project_id = :pid AND beat_id = :bid",
        pid=project_id,
        bid=str(beat["id"]),
    )
    spec_version = int((max_spec or {}).get("version") or 0) + 1
    if previous:
        await session.execute(
            text("UPDATE beat_render_specs SET is_current = FALSE WHERE id = :id"),
            {"id": previous["id"]},
        )

    scene = scene or {}
    actions = [
        {
            "actor": fact["entity_id"],
            "field": fact["field"],
            "to_value": fact["to_value"],
        }
        for fact in facts
        if fact["entity_type"] == "character"
    ]
    # 作者手工改过的两样东西不能被重建冲掉：呈现顺序（按 delta_item_id）与
    # 禁写项。事实本身仍然只由 Delta 决定（FR-DIR-12「不可改事实」）。
    previous_spec = (previous or {}).get("spec") or {}
    must_not_include = list(previous_spec.get("must_not_include") or [])
    presentation_order = previous_spec.get("presentation_order")

    # 双轨制集成：提取对应的戏剧意图（dramatic_intent），作为正文戏剧化渲染主干
    dramatic_intent: dict[str, Any] = {}
    if delta_id:
        opt_row = await fetch_one(
            session,
            "SELECT dramatic_intent FROM choice_options WHERE project_id = :pid AND state_delta_id = :did LIMIT 1",
            pid=project_id,
            did=delta_id,
        )
        if opt_row and opt_row.get("dramatic_intent"):
            dramatic_intent = opt_row["dramatic_intent"]

    dramatic_goal = dramatic_intent.get("dramatic_goal") or scene.get("conflict") or ""
    emotional_shift = dramatic_intent.get("emotional_shift") or scene.get("outcome") or ""
    dialogue_subtext = dramatic_intent.get("dialogue_subtext") or ""
    info_gap = dramatic_intent.get("information_gap") or ""
    forbidden = dramatic_intent.get("forbidden_reveals") or []
    if isinstance(forbidden, list):
        for f in forbidden:
            if f and f not in must_not_include:
                must_not_include.append(str(f))

    body = {
        "beat_id": str(beat["id"]),
        "chapter_id": str(chapter["id"]),
        "scene_id": str(beat["scene_id"]) if beat.get("scene_id") else None,
        "state_version": state_version,
        "delta_id": delta_id,
        "pov": str(scene["pov_character"]) if scene.get("pov_character") else None,
        "location": scene.get("location_name"),
        "emotion_turn": {
            "conflict": scene.get("conflict"),
            "outcome": scene.get("outcome"),
            "shift": emotional_shift,
        },
        "dramatic_intent": {
            "dramatic_goal": dramatic_goal,
            "emotional_shift": emotional_shift,
            "information_gap": info_gap,
            "dialogue_subtext": dialogue_subtext,
            "forbidden_reveals": forbidden,
        },
        "actions": actions,
        "dialogue_intents": [dialogue_subtext] if dialogue_subtext else [],
        "facts_to_present": facts,
        "presentation_order": presentation_order
        if presentation_order is not None
        else [fact.get("delta_item_id") for fact in facts],
        "must_include": [
            f"{fact['entity_type']}.{fact['field']}" for fact in facts
        ],
        "must_not_include": must_not_include,
    }

    inserted = await fetch_one(
        session,
        """
        INSERT INTO beat_render_specs
            (project_id, beat_id, spec_version, is_current, chapter_id, spec,
             derived_from_delta_id)
        VALUES
            (:pid, :bid, :version, TRUE, :cid, CAST(:spec AS JSONB), :delta)
        RETURNING id
        """,
        pid=project_id,
        bid=str(beat["id"]),
        version=spec_version,
        cid=str(chapter["id"]),
        spec=json_dumps(body),
        delta=delta_id,
    )
    return str(inserted["id"]), True


async def _write_transition_spec(
    session: AsyncSession,
    project_id: str,
    chapter: dict[str, Any],
    beat: dict[str, Any],
) -> str:
    """Keep a transition Beat's authored spec intact across spec rebuilds.

    `assign_presentation` re-derives every Beat of the chapter on each commit.
    For a normal Beat that is correct; for a transition Beat it would replace
    the authored `focus: atmosphere_transition` body with a generic one. The
    spec is therefore kept as long as it still satisfies the invariant, and
    repaired (new version) only if something else corrupted it.
    """
    previous = await fetch_one(
        session,
        "SELECT id, spec FROM beat_render_specs "
        "WHERE project_id = :pid AND beat_id = :bid AND is_current",
        pid=project_id,
        bid=str(beat["id"]),
    )
    previous_spec = (previous or {}).get("spec") or {}
    if (
        previous
        and previous_spec.get("facts_to_present") == []
        and previous_spec.get("focus") == TRANSITION_FOCUS
    ):
        return str(previous["id"])

    max_spec = await fetch_one(
        session,
        "SELECT COALESCE(MAX(spec_version), 0) AS version FROM beat_render_specs "
        "WHERE project_id = :pid AND beat_id = :bid",
        pid=project_id,
        bid=str(beat["id"]),
    )
    spec_version = int((max_spec or {}).get("version") or 0) + 1
    if previous:
        await session.execute(
            text("UPDATE beat_render_specs SET is_current = FALSE WHERE id = :id"),
            {"id": previous["id"]},
        )
    inserted = await fetch_one(
        session,
        """
        INSERT INTO beat_render_specs
            (project_id, beat_id, spec_version, is_current, chapter_id, spec)
        VALUES
            (:pid, :bid, :version, TRUE, :cid, CAST(:spec AS JSONB))
        RETURNING id
        """,
        pid=project_id,
        bid=str(beat["id"]),
        version=spec_version,
        cid=str(chapter["id"]),
        spec=json_dumps(
            transition_spec(
                summary=beat.get("delta_summary"),
                beat_id=str(beat["id"]),
                chapter_id=str(chapter["id"]),
                scene_id=str(beat["scene_id"]) if beat.get("scene_id") else None,
            )
        ),
    )
    return str(inserted["id"])


async def write_spec_body(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    beat_id: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """把给定的 spec body 写成新版本并置为当前（作者手工调整走这里）。

    不重算事实：调用方只应改 `presentation_order` / `must_not_include`。
    """
    previous = await fetch_one(
        session,
        "SELECT id FROM beat_render_specs WHERE project_id = :pid AND beat_id = :bid "
        "AND is_current",
        pid=project_id,
        bid=beat_id,
    )
    max_spec = await fetch_one(
        session,
        "SELECT COALESCE(MAX(spec_version), 0) AS version FROM beat_render_specs "
        "WHERE project_id = :pid AND beat_id = :bid",
        pid=project_id,
        bid=beat_id,
    )
    spec_version = int((max_spec or {}).get("version") or 0) + 1
    if previous:
        await session.execute(
            text("UPDATE beat_render_specs SET is_current = FALSE WHERE id = :id"),
            {"id": previous["id"]},
        )
    return await fetch_one(
        session,
        """
        INSERT INTO beat_render_specs
            (project_id, beat_id, spec_version, is_current, chapter_id, spec)
        VALUES
            (:pid, :bid, :version, TRUE, :cid, CAST(:spec AS JSONB))
        RETURNING *
        """,
        pid=project_id,
        bid=beat_id,
        version=spec_version,
        cid=chapter_id,
        spec=json_dumps(body),
    )


async def rebuild_beat_specs(
    session: AsyncSession,
    project_id: str,
    chapter: dict[str, Any],
    beat_ids: list[str],
    *,
    state_version: int,
    delta_id: str | None = None,
    branch_no: int | None = None,
) -> dict[str, str]:
    """Re-derive the cumulative spec of each given Beat from the Delta log.

    Every Beat of a rendered chapter needs a spec — even an empty one — because
    the spec is the render input contract. Beats without facts still get the
    scene framing (pov / location / emotion turn).

    Transition Beats are the one exception: their spec is authored, not derived.
    If a fact ever reaches one, that is a contract violation and the commit is
    rejected here rather than silently rendering state changes on a Beat that is
    documented to carry none (PRD guardrail, review #11).
    """
    if branch_no is None:
        project = await fetch_one(
            session,
            "SELECT current_branch FROM projects WHERE id = :pid",
            pid=project_id,
        )
        branch_no = int((project or {}).get("current_branch") or 1)

    spec_ids: dict[str, str] = {}
    for beat_id in beat_ids:
        beat = await fetch_one(
            session,
            "SELECT id, scene_id, beat_type, delta_summary FROM beats "
            "WHERE project_id = :pid AND id = :bid",
            pid=project_id,
            bid=beat_id,
        )
        if not beat:
            continue
        if str(beat.get("beat_type")) == TRANSITION_BEAT_TYPE:
            facts = await _beat_facts(session, project_id, beat_id, branch_no)
            if facts:
                raise HardValidationFailed(
                    "transition beat must not carry facts",
                    details={
                        "beat_id": beat_id,
                        "chapter_id": str(chapter["id"]),
                        "fact_count": len(facts),
                        "fields": [
                            f"{fact['entity_type']}.{fact['field']}" for fact in facts
                        ],
                    },
                )
            spec_ids[beat_id] = await _write_transition_spec(
                session, project_id, chapter, beat
            )
            continue
        facts = await _beat_facts(session, project_id, beat_id, branch_no)
        spec_id, _created = await _write_spec(
            session,
            project_id,
            chapter,
            beat,
            facts,
            state_version=state_version,
            delta_id=delta_id,
        )
        spec_ids[beat_id] = spec_id
    return spec_ids


async def _assert_must_present_coverage(
    session: AsyncSession, delta_id: str
) -> None:
    """文档 §889 第 6 条：must_present 的明细必须有且仅有一个 enact 主呈现。

    `uq_delta_item_primary` 已经保证「最多一个」，这里补的是「至少一个」——
    跨行约束只能靠事务内校验，`ON CONFLICT DO NOTHING` 悄悄跳过一条也不会
    被发现，除非当场数一遍。
    """
    rows = await fetch_all(
        session,
        """
        SELECT i.id,
               count(bdi.id) FILTER (WHERE bdi.is_primary AND bdi.mode = 'enact') AS primaries
        FROM delta_items i
        LEFT JOIN beat_delta_items bdi ON bdi.delta_item_id = i.id
        WHERE i.delta_id = :did AND i.must_present
        GROUP BY i.id
        """,
        did=delta_id,
    )
    uncovered = [str(row["id"]) for row in rows if int(row["primaries"] or 0) != 1]
    if uncovered:
        raise HardValidationFailed(
            "every must-present item needs exactly one enact primary presentation",
            details={"delta_id": delta_id, "delta_item_ids": uncovered},
        )


async def assign_presentation(
    session: AsyncSession,
    project_id: str,
    chapter: dict[str, Any],
    items: list[dict[str, Any]],
    delta_id: str,
    state_version: int,
) -> list[str]:
    """Assign a Delta's must-present items to a Beat and refresh the specs.

    Only `must_present = true` items are assigned. A `false` item is a pure
    behind-the-scenes fact: it still moves state, but the prose owes it no
    position, so forcing it onto a Beat would make the renderer write it out
    (Narrator is told to present every `facts_to_present` entry).

    The obligation is checked here, in the assignment transaction, rather than
    left to the gate: 文档 §889 第 6 条 says every must-present item has exactly
    one `enact` primary. A gate-time check would only surface it on a chapter
    the author is already trying to render.
    """
    target_items = [item for item in items if item.get("must_present", True)]
    if not target_items:
        return []

    beat = await _presentation_beat(session, project_id, chapter)
    if str(beat.get("beat_type")) == TRANSITION_BEAT_TYPE:
        # Defensive: `_presentation_beat` already excludes them. Asserting here
        # keeps the invariant next to the INSERT that would violate it.
        raise HardValidationFailed(
            "transition beat cannot be the presentation beat of a Delta",
            details={"beat_id": str(beat["id"]), "chapter_id": str(chapter["id"])},
        )
    beat_id = str(beat["id"])

    for item in target_items:
        await session.execute(
            text(
                """
                INSERT INTO beat_delta_items
                    (beat_id, delta_item_id, mode, is_primary, project_id, chapter_id)
                VALUES (:bid, :diid, 'enact', TRUE, :pid, :cid)
                ON CONFLICT (beat_id, delta_item_id) DO NOTHING
                """
            ),
            {
                "bid": beat_id,
                "diid": item["id"],
                "pid": project_id,
                "cid": str(chapter["id"]),
            },
        )

    await _assert_must_present_coverage(session, delta_id)

    chapter_beats = await fetch_all(
        session,
        "SELECT id FROM beats WHERE project_id = :pid AND chapter_id = :cid",
        pid=project_id,
        cid=str(chapter["id"]),
    )
    spec_ids = await rebuild_beat_specs(
        session,
        project_id,
        chapter,
        [str(row["id"]) for row in chapter_beats],
        state_version=state_version,
        delta_id=delta_id,
    )
    # `CommitResult.spec_ids` reports the specs this Delta produced, i.e. the
    # Beat it was assigned to (other Beats only keep their framing spec).
    touched = spec_ids.get(beat_id)
    return [touched] if touched else []
