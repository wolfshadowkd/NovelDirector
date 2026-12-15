"""Chapter Spec：渲染的唯一输入契约。

方案把正文生成拆成 Direction → Scene → Beat → Render 四段，并在 Provenance
的依赖链里引用 `Chapter Spec v1`——但全文从未定义这个对象。缺失它会造成两个
直接后果：渲染器没有稳定的输入契约；上游（Planning/Bible）一变，无法判断
哪一章的细纲要重做。

本模块按方案的三段式补上这个对象，并明确它是**设计产物**：
- 不含正文，不含状态；只回答「这一章写什么、按什么顺序写」；
- 版本化，重编译产生新版本，旧版本保留；
- `compiled_from` 记录 Bible/Contract/Planning 的版本，供 Provenance 判断过期。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.core.model_config import model_config_manager
from app.db.session import fetch_all, fetch_one
from app.services.arch_v2 import context as context_service
from app.services.arch_v2.authority import CHAPTER_SPEC
from app.services.arch_v2.provenance import revalidate, upsert_edge
from app.services.common import json_dumps, transaction
from app.services.model_gateway import model_gateway

DIRECTION_SYSTEM = """你是一名商业网文章节导演。

任务：根据 Story Kernel、Bible、当前世界状态、规划与 Contract，给出本章方向。

规则：
1. 章节方向必须服务于当前规划节点，不得另起一条主线。
2. 必须给出：本章目标、核心冲突、转折点、结尾钩子、目标情绪。
3. 不得增加会改变 Canon 的重要事实；不得让人物使用未知信息。
4. 不得违反 Contract 的硬约束。
5. 不确定的信息写入 unknown_notes，不要补全。

输出 JSON：
{"chapter_no":1,"goal":"","conflict":"","turning_point":"","hook":"",
 "pov_character_id":null,"target_emotion":"","must_happen":[],"unknown_notes":[]}
输出只包含 JSON。"""

SCENE_SYSTEM = """你是一名场景设计师。

任务：把已确认的章节方向拆成 2-4 个 Scene。

规则：
1. 每个 Scene 必须有目标、冲突、结果（win/lose/win_at_cost/revelation/draw）。
2. Scene 之间必须有因果推进，不得并列堆叠。
3. 只使用已确认的人物、地点与规则。
4. 不得提前揭示未允许的真相。

输出 JSON：
{"scenes":[{"scene_key":"scene_1","seq":1,"goal":"","conflict":"","outcome":"win",
 "location_name":"","pov_character_id":null}]}
输出只包含 JSON。"""

BEAT_SYSTEM = """你是一名节拍设计师。

任务：把每个 Scene 拆成 2-5 个 Beat，并标注每个 Beat 造成的状态变化。

规则：
1. Beat 是戏剧单位，不是正文句子。
2. changes 只记录明确发生的变化；不确定就不写。
3. change 结构：{"domain":"character|relationship|item_holding|knowledge|thread|
   foreshadow|timeline|truth_fragment|world|goal|character_goal",
   "entity_id":"","path":"field","operation":"","value":null}
4. 不得编造实体 ID；只能使用上下文中出现过的人物/物品/线索 ID。

输出 JSON：
{"scenes":[{"scene_key":"scene_1","beats":[{"beat_key":"beat_1","seq":1,
 "beat_type":"action","description":"","changes":[]}]}]}
输出只包含 JSON。"""


async def _ask(
    session: AsyncSession,
    *,
    node: str,
    system: str,
    user: str,
    fallback: Any,
    user_id: str | None,
    max_tokens: int = 16384,
) -> dict[str, Any]:
    # 真实模型失败就报错（网关已重试）；确定性 fallback 只留给 fake provider。
    is_fake = model_config_manager.get_config().provider == "fake"
    try:
        response = await model_gateway.chat_completion(
            node=node,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            session=session,
            user_id=user_id,
            prompt_template=f"architecture_{node}",
            prompt_version="v1",
            temperature=0.5,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            fallback_fn=(lambda: fallback) if is_fake else None,
        )
        parsed = response.parsed_json
        return parsed if isinstance(parsed, dict) else (fallback if is_fake else {})
    except Exception as exc:  # noqa: BLE001
        if not is_fake:
            raise HardValidationFailed(f"{node} 节点失败：{exc}，请重试") from exc
        return fallback


def _plan_chapter(plan_snapshot: dict[str, Any], chapter_no: int) -> dict[str, Any]:
    """从规划快照里取第 N 章的骨架。快照形状在历史版本里变过，按宽容方式找。"""
    chapters: list[dict[str, Any]] = []
    if isinstance(plan_snapshot.get("chapters"), list):
        chapters = [c for c in plan_snapshot["chapters"] if isinstance(c, dict)]
    for volume in plan_snapshot.get("volumes") or []:
        if isinstance(volume, dict) and isinstance(volume.get("chapters"), list):
            chapters.extend(c for c in volume["chapters"] if isinstance(c, dict))
    if not chapters:
        return {}
    index = max(0, min(len(chapters) - 1, chapter_no - 1))
    return chapters[index]


def _fallback_direction(chapter_no: int, plan_chapter: dict[str, Any]) -> dict[str, Any]:
    return {
        "chapter_no": chapter_no,
        "goal": str(plan_chapter.get("goal_text") or plan_chapter.get("title") or "")[:300]
        or f"推进第 {chapter_no} 章的当前主线",
        "conflict": "主角的目标与当前阻碍正面相撞",
        "turning_point": "获取一条改变判断的新信息",
        "hook": "一个尚未解释的异常出现",
        "pov_character_id": None,
        "target_emotion": "紧张",
        "must_happen": [],
        "unknown_notes": [],
    }


def _fallback_scenes(plan_chapter: dict[str, Any]) -> list[dict[str, Any]]:
    raw = plan_chapter.get("scenes") or []
    if raw:
        return [
            {
                "scene_key": f"scene_{index + 1}",
                "seq": index + 1,
                "goal": str(scene.get("goal_text") or "")[:300],
                "conflict": "",
                "outcome": "advance",
                "location_name": scene.get("location_name"),
                "pov_character_id": None,
            }
            for index, scene in enumerate(raw[:4])
            if isinstance(scene, dict)
        ]
    return [
        {
            "scene_key": "scene_1",
            "seq": 1,
            "goal": "主角尝试推进目标，遇到阻碍",
            "conflict": "目标与代价冲突",
            "outcome": "win_at_cost",
            "location_name": None,
            "pov_character_id": None,
        }
    ]


def _fallback_beats(scenes: list[dict[str, Any]], plan_chapter: dict[str, Any]) -> list[dict[str, Any]]:
    plan_scenes = plan_chapter.get("scenes") or []
    out: list[dict[str, Any]] = []
    for index, scene in enumerate(scenes):
        raw_beats = []
        if index < len(plan_scenes) and isinstance(plan_scenes[index], dict):
            raw_beats = plan_scenes[index].get("beats") or []
        beats = []
        for beat_index, beat in enumerate(raw_beats[:5]):
            beats.append(
                {
                    "beat_key": f"beat_{index + 1}_{beat_index + 1}",
                    "seq": beat_index + 1,
                    "beat_type": str((beat or {}).get("beat_type") or "action"),
                    "description": str((beat or {}).get("summary") or "")[:400],
                    "changes": [],
                }
            )
        if not beats:
            beats = [
                {
                    "beat_key": f"beat_{index + 1}_1",
                    "seq": 1,
                    "beat_type": "action",
                    "description": scene.get("goal") or "推进本场目标",
                    "changes": [],
                }
            ]
        out.append({"scene_key": scene["scene_key"], "beats": beats})
    return out


def _validate_spec(direction: dict[str, Any], scenes: list[dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    if not str(direction.get("goal") or "").strip():
        problems.append("章节方向缺少目标")
    if not scenes:
        problems.append("章节没有任何 Scene")
    for scene in scenes:
        if not str(scene.get("goal") or "").strip():
            problems.append(f"{scene.get('scene_key') or 'Scene'} 缺少目标")
        if not scene.get("beats"):
            problems.append(f"{scene.get('scene_key') or 'Scene'} 没有任何 Beat")
    return problems


async def compile_spec(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_id: str,
    user_id: str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """编译一章的 Chapter Spec（Direction + Scene + Beat 三段）。"""
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no, title, pov_character FROM chapters "
        "WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    chapter_no = int(chapter["chapter_no"])

    assembled = await context_service.assemble(
        session, project_id, chapter_no=chapter_no, budget_tokens=9000
    )
    context = assembled["context"]
    planning = await context_service.load_planning(session, project_id)
    plan_chapter = _plan_chapter(planning.get("snapshot") or {}, chapter_no)

    base_user = (
        f"第 {chapter_no} 章。\n"
        f"【Story Kernel】\n{json_dumps(context.get('kernel') or {})}\n"
        f"【Bible】\n{json_dumps(context.get('bible') or {})}\n"
        f"【规划（本章骨架）】\n{json_dumps(plan_chapter)}\n"
        f"【Contract】\n{json_dumps(context.get('contract') or {})}\n"
        f"【世界状态】\n{json_dumps(context.get('world_state') or {})}"
    )

    direction_raw = await _ask(
        session,
        node="chapter_direction",
        system=DIRECTION_SYSTEM,
        user=base_user,
        fallback=_fallback_direction(chapter_no, plan_chapter),
        user_id=user_id,
    )
    direction = _normalize_direction(direction_raw, chapter_no, chapter)

    scenes_raw = await _ask(
        session,
        node="scene_design",
        system=SCENE_SYSTEM,
        user=base_user + f"\n【章节方向】\n{json_dumps(direction)}",
        fallback={"scenes": _fallback_scenes(plan_chapter)},
        user_id=user_id,
    )
    scenes = _normalize_scenes(scenes_raw.get("scenes") if isinstance(scenes_raw, dict) else [])

    beats_raw = await _ask(
        session,
        node="beat_design",
        system=BEAT_SYSTEM,
        user=base_user
        + f"\n【章节方向】\n{json_dumps(direction)}"
        + f"\n【Scenes】\n{json_dumps(scenes)}",
        fallback={"scenes": _fallback_beats(scenes, plan_chapter)},
        user_id=user_id,
    )
    scene_beats = _normalize_beats(
        beats_raw.get("scenes") if isinstance(beats_raw, dict) else [], scenes
    )
    scenes = [scene for scene in scene_beats]
    problems = _validate_spec(direction, scenes)
    if not scenes and model_config_manager.get_config().provider != "fake":
        raise HardValidationFailed("章节 spec 没有生成出任何场景，请重试")

    from app.services.arch_v2 import documents as document_service

    bible_doc = await document_service.current_bible(session, project_id)
    compiled_from = {
        "bible_version": (bible_doc or {}).get("version") or 0,
        "contract_version": 0,
        "plan_version": planning.get("version") or 0,
        "plan_node_ids": [],
        "budget": assembled["budget"],
    }

    spec = {
        "chapter_id": chapter_id,
        "chapter_no": chapter_no,
        "direction": direction,
        "scenes": scenes,
        "status": "draft",
        "compiled_from": compiled_from,
        "problems": problems,
    }
    if persist:
        spec = await _persist_spec(session, project_id, spec)
        await _record_edges(session, project_id, spec)
    return spec


def _normalize_direction(
    raw: dict[str, Any], chapter_no: int, chapter: dict[str, Any]
) -> dict[str, Any]:
    return {
        "chapter_no": chapter_no,
        "goal": str(raw.get("goal") or "").strip()[:400] or f"推进第 {chapter_no} 章目标",
        "conflict": str(raw.get("conflict") or "").strip()[:400],
        "turning_point": str(raw.get("turning_point") or "").strip()[:400],
        "hook": str(raw.get("hook") or "").strip()[:400],
        "pov_character_id": raw.get("pov_character_id") or chapter.get("pov_character"),
        "target_emotion": str(raw.get("target_emotion") or "").strip()[:60],
        "must_happen": [
            str(item)[:200] for item in (raw.get("must_happen") or []) if str(item).strip()
        ][:10],
        "unknown_notes": [
            str(item)[:200] for item in (raw.get("unknown_notes") or []) if str(item).strip()
        ][:10],
    }


def _normalize_scenes(raw: list[Any]) -> list[dict[str, Any]]:
    scenes: list[dict[str, Any]] = []
    for index, item in enumerate(raw[:4]):
        if not isinstance(item, dict):
            continue
        scenes.append(
            {
                "scene_key": str(item.get("scene_key") or f"scene_{index + 1}"),
                "seq": index + 1,
                "goal": str(item.get("goal") or "").strip()[:400],
                "conflict": str(item.get("conflict") or "").strip()[:400],
                "outcome": str(item.get("outcome") or "advance"),
                "location_name": item.get("location_name"),
                "pov_character_id": item.get("pov_character_id"),
                "beats": [],
            }
        )
    return scenes


def _normalize_beats(raw: list[Any], scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key = {str(item.get("scene_key")): item for item in raw if isinstance(item, dict)}
    out: list[dict[str, Any]] = []
    for index, scene in enumerate(scenes):
        source = by_key.get(scene["scene_key"]) or (raw[index] if index < len(raw) else {})
        beats: list[dict[str, Any]] = []
        for beat_index, beat in enumerate((source.get("beats") or [])[:6]):
            if not isinstance(beat, dict):
                continue
            beats.append(
                {
                    "beat_key": str(beat.get("beat_key") or f"beat_{index + 1}_{beat_index + 1}"),
                    "seq": beat_index + 1,
                    "beat_type": str(beat.get("beat_type") or "action")[:20],
                    "description": str(beat.get("description") or "").strip()[:600],
                    "changes": _normalize_changes(beat.get("changes")),
                }
            )
        # 模型没给这一场的 beat 就留空：结构层不替它编一拍。下游渲染会因此
        # 少一段事实，但不会把编出来的拍子写进正文。
        out.append({**scene, "beats": beats})
    return out


def _normalize_changes(raw: Any) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, str):
            changes.append({"domain": "character", "entity_id": None, "path": item, "operation": "update", "value": None})
            continue
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "").strip()
        path = str(item.get("path") or "").strip()
        if not domain or not path:
            continue
        changes.append(
            {
                "domain": domain,
                "entity_id": item.get("entity_id"),
                "path": path,
                "operation": str(item.get("operation") or "update"),
                "value": item.get("value"),
            }
        )
    return changes[:20]


async def _persist_spec(
    session: AsyncSession, project_id: str, spec: dict[str, Any]
) -> dict[str, Any]:
    async with transaction(session):
        version = int(
            (
                await fetch_one(
                    session,
                    "SELECT COALESCE(MAX(version), 0) AS v FROM chapter_specs "
                    "WHERE project_id = :pid AND chapter_id = :cid",
                    pid=project_id,
                    cid=spec["chapter_id"],
                )
                or {}
            ).get("v")
            or 0
        ) + 1
        await session.execute(
            text(
                "UPDATE chapter_specs SET status = 'superseded' "
                "WHERE project_id = :pid AND chapter_id = :cid AND status <> 'superseded'"
            ),
            {"pid": project_id, "cid": spec["chapter_id"]},
        )
        row = await fetch_one(
            session,
            """
            INSERT INTO chapter_specs
                (project_id, chapter_id, version, direction, scenes, status, compiled_from)
            VALUES (:pid, :cid, :version, CAST(:direction AS JSONB),
                    CAST(:scenes AS JSONB), 'draft', CAST(:compiled AS JSONB))
            RETURNING *
            """,
            pid=project_id,
            cid=spec["chapter_id"],
            version=version,
            direction=json_dumps(spec["direction"]),
            scenes=json_dumps(spec["scenes"]),
            compiled=json_dumps(spec["compiled_from"]),
        )
    return {
        "id": str(row["id"]),
        "chapter_id": str(row["chapter_id"]),
        "version": int(row["version"]),
        "chapter_no": spec["chapter_no"],
        "direction": row["direction"],
        "scenes": row["scenes"],
        "status": row["status"],
        "compiled_from": row["compiled_from"],
        "problems": spec["problems"],
    }


async def _record_edges(session: AsyncSession, project_id: str, spec: dict[str, Any]) -> None:
    compiled = spec.get("compiled_from") or {}
    await upsert_edge(
        session,
        project_id,
        source_object_type="story_bible",
        source_object_id=None,
        source_version=int(compiled.get("bible_version") or 0),
        target_object_type=CHAPTER_SPEC,
        target_object_id=spec["id"],
        target_version=int(spec["version"]),
        dependency_type="hard",
        reason="Chapter Spec 依据 Bible 编译",
    )
    await upsert_edge(
        session,
        project_id,
        source_object_type="story_planning",
        source_object_id=None,
        source_version=int(compiled.get("plan_version") or 0),
        target_object_type=CHAPTER_SPEC,
        target_object_id=spec["id"],
        target_version=int(spec["version"]),
        dependency_type="hard",
        reason="Chapter Spec 依据 Planning 编译",
    )
    await revalidate(
        session,
        project_id,
        target_object_type=CHAPTER_SPEC,
        target_object_id=spec["id"],
        target_version=int(spec["version"]),
        reason="重新编译",
    )


async def get_spec(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any] | None:
    row = await fetch_one(
        session,
        """
        SELECT * FROM chapter_specs
        WHERE project_id = :pid AND chapter_id = :cid
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not row:
        return None
    return {
        "id": str(row["id"]),
        "chapter_id": str(row["chapter_id"]),
        "version": int(row["version"]),
        "direction": row["direction"],
        "scenes": row["scenes"],
        "status": row["status"],
        "compiled_from": row["compiled_from"],
        "problems": [],
    }


async def approve_spec(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any]:
    spec = await get_spec(session, project_id, chapter_id)
    if not spec:
        raise NotFound("chapter spec not found", details={"chapter_id": chapter_id})
    async with transaction(session):
        await session.execute(
            text("UPDATE chapter_specs SET status = 'approved', updated_at = now() WHERE id = :sid"),
            {"sid": spec["id"]},
        )
    spec["status"] = "approved"
    return spec


async def list_specs(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT s.id, s.chapter_id, s.version, s.status, s.direction, c.chapter_no
        FROM chapter_specs s
        JOIN chapters c ON c.id = s.chapter_id
        WHERE s.project_id = :pid
        ORDER BY c.chapter_no, s.version DESC
        """,
        pid=project_id,
    )
