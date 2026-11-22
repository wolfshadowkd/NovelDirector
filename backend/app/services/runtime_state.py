"""Runtime State v2.0 服务层：初始化与运行时状态映射。"""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.schemas.contracts import NovelBibleV2
from app.schemas.contract_v2 import StoryContractV2
from app.schemas.genesis import GenesisV2
from app.schemas.runtime_state import (
    ChapterEditorialContext,
    CharacterKnowledgeState,
    CharacterRuntimeState,
    ForeshadowRuntimeState,
    InventoryRuntimeItem,
    KnowledgeFact,
    MustHappenCheckItem,
    MysteryRuntimeState,
    NarrativeTracker,
    RelationshipRuntimeState,
    RuntimeStateV2,
    ThreadRuntimeState,
    WorldSnapshotCore,
)

logger = logging.getLogger("noveldirector.runtime_state")


def _get(obj: Any, path: str, default: Any = None) -> Any:
    current = obj
    for part in path.split("."):
        if current is None:
            return default
        if isinstance(current, dict):
            current = current.get(part, default)
        elif hasattr(current, part):
            current = getattr(current, part, default)
        else:
            return default
    return current


def init_runtime_state_v2(
    story_id: str,
    genesis: Any,
    bible: Any,
    contract: Optional[Any] = None,
    architecture: Optional[Any] = None,
    plan: Optional[Any] = None,
) -> RuntimeStateV2:
    """确定性从 Genesis + Bible + Contract 初始化 RuntimeStateV2(state_version=0)。

    无需调用任何 LLM。
    """
    # 建立 Bible 角色快速检索表
    bible_characters = _get(bible, "characters", []) or []
    char_meta_map: dict[str, dict[str, str]] = {}
    for bc in bible_characters:
        cid = _get(bc, "character_id")
        if cid:
            char_meta_map[cid] = {
                "name": str(_get(bc, "name") or "未命名"),
                "role_tier": str(_get(bc, "role_tier") or "supporting"),
            }

    # 1. 组装 WorldSnapshotCore
    genesis_state = _get(genesis, "state") or genesis
    starting_loc = _get(genesis_state, "starting_location") or _get(genesis, "starting_location")
    active_loc_id = str(_get(starting_loc, "location_id") or "loc_start")
    active_loc_env = str(_get(starting_loc, "environment") or _get(starting_loc, "environment_description") or "")

    char_inits = _get(genesis_state, "character_inits") or _get(genesis_state, "character_states") or _get(genesis, "character_inits") or []
    char_states: dict[str, CharacterRuntimeState] = {}
    for c in char_inits:
        cid = str(_get(c, "character_id") or "")
        if not cid:
            continue
        meta = char_meta_map.get(cid, {"name": cid, "role_tier": "supporting"})
        role_tier_val = meta["role_tier"]
        if role_tier_val not in ("protagonist", "key_partner", "antagonist", "supporting"):
            role_tier_val = "supporting"

        raw_exist = str(_get(c, "existence") or "alive")
        if raw_exist in ("active_on_stage", "alive_off_stage", "alive"):
            char_status = "alive"
        elif raw_exist in ("dead_before_opening", "dead"):
            char_status = "dead"
        elif raw_exist in ("not_yet_introduced", "not_introduced"):
            char_status = "not_introduced"
        else:
            char_status = "unknown"

        char_states[cid] = CharacterRuntimeState(
            character_id=cid,
            name=meta["name"],
            role_tier=role_tier_val,  # type: ignore[arg-type]
            status=char_status,  # type: ignore[arg-type]
            physical_condition=_get(c, "physical_condition"),
            emotional_state=str(_get(c, "emotional_state") or "平静"),
            current_location_id=str(_get(c, "starting_location_id") or active_loc_id),
            immediate_goal=_get(c, "immediate_goal"),
            stats={},
        )

    rel_states: list[RelationshipRuntimeState] = []
    rel_inits = _get(genesis_state, "relationship_states") or _get(genesis_state, "relationship_inits") or _get(genesis, "relationship_states") or _get(genesis, "relationship_inits") or []
    for r in rel_inits:
        cids = list(_get(r, "character_ids", []) or [])
        if len(cids) >= 2:
            rel_states.append(
                RelationshipRuntimeState(
                    character_ids=cids[:2],
                    relation_type=str(_get(r, "relation_type") or "未知"),
                    affinity=int(_get(r, "affinity", 0) or 0),
                    trust=int(_get(r, "trust", 0) or 0),
                    current_dynamic=str(_get(r, "current_dynamic") or "平稳"),
                )
            )

    inv_states: list[InventoryRuntimeItem] = []
    inv_inits = _get(genesis_state, "inventory_states") or _get(genesis_state, "inventory_inits") or _get(genesis, "inventory_states") or _get(genesis, "inventory_inits") or []
    for i in inv_inits:
        inv_states.append(
            InventoryRuntimeItem(
                owner_character_id=str(_get(i, "owner_character_id") or ""),
                item_id=_get(i, "item_id"),
                item_name=str(_get(i, "item_name") or "未命名物品"),
                quantity_or_state=str(_get(i, "state_note") or _get(i, "quantity_or_state") or "正常"),
                persistence="standard",
            )
        )

    know_states: dict[str, CharacterKnowledgeState] = {}
    know_inits = _get(genesis_state, "knowledge_states") or _get(genesis_state, "knowledge_inits") or _get(genesis, "knowledge_states") or _get(genesis, "knowledge_inits") or []
    for k in know_inits:
        k_cid = str(_get(k, "character_id") or "")
        if not k_cid:
            continue
        raw_facts = list(_get(k, "known_facts", []) or [])
        facts = [
            KnowledgeFact(fact_key=f"init_k_{idx + 1}", fact=str(f), persistence="standard")
            for idx, f in enumerate(raw_facts)
        ]
        know_states[k_cid] = CharacterKnowledgeState(character_id=k_cid, facts=facts)

    world_snapshot = WorldSnapshotCore(
        world_conditions=list(_get(genesis_state, "world_conditions", []) or _get(genesis, "world_conditions", []) or []),
        active_location_id=active_loc_id,
        active_location_env=active_loc_env,
        character_states=char_states,
        relationship_states=rel_states,
        inventory_states=inv_states,
        knowledge_states=know_states,
        faction_states={},
        active_pressures=list(_get(genesis_state, "active_pressures", []) or _get(genesis, "active_pressures", []) or []),
        world_flags={"reset_count": 0},
    )

    # 2. 组装 NarrativeTracker
    threads: dict[str, ThreadRuntimeState] = {}
    arch_threads = _get(architecture, "narrative_threads", []) or []
    for t in arch_threads:
        tid = str(_get(t, "thread_id") or _get(t, "local_key") or "t_main")
        tname = str(_get(t, "name") or _get(t, "theme") or "主线叙事")
        ttype = _get(t, "thread_type") or "main"
        if ttype not in ("main", "secondary", "supporting"):
            ttype = "main"
        threads[tid] = ThreadRuntimeState(
            thread_id=tid,
            name=tname,
            thread_type=ttype,  # type: ignore[arg-type]
            state="open",
            progress=0.0,
        )
    if not threads:
        threads["t1"] = ThreadRuntimeState(thread_id="t1", name="主线核心矛盾", thread_type="main", state="open", progress=0.0)

    foreshadows: dict[str, ForeshadowRuntimeState] = {}
    plan_fw = _get(plan, "foreshadow_windows", []) or []
    for idx, fw in enumerate(plan_fw):
        fid = str(_get(fw, "foreshadow_id") or f"f{idx + 1}")
        desc = str(_get(fw, "description") or "")
        close_ch = _get(fw, "close_by_chapter")
        foreshadows[fid] = ForeshadowRuntimeState(
            foreshadow_id=fid,
            summary=desc,
            importance=3,
            status="unplanted",
            promised_close_chapter=int(close_ch) if close_ch is not None else None,
        )

    mysteries: dict[str, MysteryRuntimeState] = {}
    bible_mysteries = _get(bible, "mystery_registry", []) or []
    for m in bible_mysteries:
        mid = str(_get(m, "mystery_id") or "")
        if mid:
            mysteries[mid] = MysteryRuntimeState(
                mystery_id=mid,
                question=str(_get(m, "question") or ""),
                protagonist_unlocked_layer=0,
                reader_revealed_layer=0,
            )

    # 提取第 1 章的 waypoints (原 must_happen)
    current_chapter_waypoints: list[MustHappenCheckItem] = []
    chapter_obs = _get(contract, "structural_obligations.chapter_obligations", []) or []
    for co in chapter_obs:
        if int(_get(co, "chapter_no") or 0) == 1:
            raw_wps = _get(co, "waypoints") or _get(co, "must_happen") or []
            for idx, wp in enumerate(raw_wps):
                current_chapter_waypoints.append(
                    MustHappenCheckItem(
                        requirement_id=f"ch1_wp_{idx + 1}",
                        description=str(wp),
                        fulfilled=False,
                    )
                )
            break

    # 提取角色初始弧光阶段 (character_arc_progress)
    character_arc_progress: dict[str, str] = {}
    char_arcs = _get(architecture, "character_arcs", []) or []
    for ca in char_arcs:
        cid = str(_get(ca, "character_id") or "")
        stages = _get(ca, "arc_stages", []) or []
        if cid and stages:
            first_stage = _get(stages[0], "stage_id")
            if first_stage:
                character_arc_progress[cid] = str(first_stage)

    narrative_tracker = NarrativeTracker(
        threads=threads,
        foreshadows=foreshadows,
        mysteries=mysteries,
        current_chapter_waypoints=current_chapter_waypoints,
        character_arc_progress=character_arc_progress,
        unlocked_timeline_guards=[],
        committed_events=[],
    )

    editorial_context = ChapterEditorialContext(
        last_beat_ending_state=None,
        recent_phrase_frequency={},
        banned_repetitions_next_beat=[],
    )

    return RuntimeStateV2(
        story_id=story_id,
        state_version=0,
        volume_no=1,
        chapter_no=1,
        beat_no=0,
        last_delta_id=None,
        world_snapshot=world_snapshot,
        narrative_tracker=narrative_tracker,
        editorial_context=editorial_context,
    )
