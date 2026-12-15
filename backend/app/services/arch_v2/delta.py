"""Delta Draft：从正文/场景提取状态变化，并在作者确认后正式提交。

方案第九部分把 Delta 拆成两步：草案（Draft）与提交（Commit）。
两个纪律必须由代码保证：

1. `before_value` 不能由模型给。模型只输出「变成什么」，旧值由投影器在提交
   事务里读取——否则模型编一个旧值，回放就永远对不上。
2. 提交前必须过确定性校验（版本、归属、伏笔窗口、生死），blocking 存在时
   直接拒绝。方案 §9.10 的 Prompt G 让模型做前置条件检查，这里不照抄：
   提交资格由 `validation.py` 计算，模型只出建议。

提交本身复用 `state.service.commit_delta`：它已经实现幂等键、advisory lock、
乐观锁、投影与回滚。重复实现一套只会让两条写路径渐渐分叉。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, HardValidationFailed, NotFound
from app.core.model_config import model_config_manager
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import DeltaDraft, DeltaItemIn
from app.services.arch_v2 import canon, validation
from app.services.common import json_dumps, transaction
from app.services.model_gateway import model_gateway
from app.services.state import service as state_service

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是一名故事状态变化提取专家。

任务：从已确认的 Scene、Beat 和正文中提取 Delta Draft。

规则：
1. 只提取明确成立的状态变化，不得推断未发生的事件。
2. 不得输出 before_value：旧值由系统读取。
3. 不得把未来规划记录成已发生事实。
4. 所有参与者必须引用已有实体 ID。
5. 事件必须关联正确的 branch、timeline 与 loop_iteration。
6. 因果关系不明确时不要编造 cause。
7. 认知变化必须明确对应具体人物。
8. 不得把读者认知写入人物知识状态。
9. 不确定的变化写入 unresolved_changes，不要硬编。

输出 JSON：
{
  "delta_draft": [
    {
      "delta_key": "delta_1",
      "subject_entity_id": "",
      "subject_entity_type": "character",
      "state_domain": "character",
      "state_path": "status",
      "operation": "update",
      "after_value": null,
      "cause_description": "",
      "source_scene_ref": "",
      "source_beat_ref": "",
      "must_present": true,
      "status": "proposed"
    }
  ],
  "knowledge_deltas": [
    {"character_id": "", "change_type": "learned", "content_ref": "", "certainty": "known"}
  ],
  "unresolved_changes": [{"description": "", "reason": ""}]
}
输出只包含 JSON。"""

#: `state_domain` -> `delta_item_entity` 枚举值。两者同名，显式列出以防改名。
_DOMAIN_ALIASES = {
    "character": "character",
    "relationship": "relationship",
    "item": "item_holding",
    "item_holding": "item_holding",
    "inventory": "item_holding",
    "knowledge": "knowledge",
    "thread": "thread",
    "plot_thread": "thread",
    "foreshadow": "foreshadow",
    "timeline": "timeline",
    "truth": "truth_fragment",
    "truth_fragment": "truth_fragment",
    "world": "world",
    "goal": "goal",
    "character_goal": "character_goal",
}

#: 这些域把「操作」直接当 field 用；其余域 field 就是 state_path。
_OPERATION_AS_FIELD = {"knowledge", "item_holding", "foreshadow", "timeline", "world"}

_OP_ALIASES = {
    "learned": "add",
    "learn": "add",
    "forgot": "remove",
    "forget": "remove",
    "gain": "gain",
    "obtain": "gain",
    "lose": "lose",
    "use": "use",
    "destroy": "destroy",
    "transfer": "transfer",
    "plant": "plant",
    "reinforce": "reinforce",
    "misdirect": "misdirect",
    "reveal": "reveal",
    "close": "close",
    "abandon": "abandon",
    "update": "update",
    "set": "set",
    "add": "add",
    "remove": "remove",
}


def _chapter_no(chapter: dict[str, Any]) -> int:
    return int(chapter.get("chapter_no") or 1)


async def extract_draft(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_id: str,
    chapter_text: str | None = None,
    spec: dict[str, Any] | None = None,
    user_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """从 Scene/Beat/正文提取一份 Delta 草案（不写 state_deltas）。"""
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no, status FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})

    project = await fetch_one(
        session,
        "SELECT state_version, current_branch, current_loop FROM projects WHERE id = :pid",
        pid=project_id,
    )
    expected_version = int((project or {}).get("state_version") or 0)

    payload = {
        "chapter_no": _chapter_no(chapter),
        "chapter_text": (chapter_text or "")[:16000],
        "chapter_spec": spec or {},
    }
    # 真实模型失败就抛错（网关已重试），不拿空草案当"提取成功"。
    # 确定性 fallback 只留给 fake provider 测试替身。
    is_fake = model_config_manager.get_config().provider == "fake"
    fallback = _fallback_delta(payload["chapter_spec"])
    try:
        response = await model_gateway.chat_completion(
            node="delta",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": "请提取 Delta Draft：\n" + json_dumps(payload)},
            ],
            session=session,
            user_id=user_id,
            prompt_template="architecture_delta_draft",
            prompt_version="v1",
            temperature=0.2,
            max_tokens=16384,
            response_format={"type": "json_object"},
            fallback_fn=(lambda: fallback) if is_fake else None,
        )
        parsed = response.parsed_json or (fallback if is_fake else {})
    except Exception as exc:  # noqa: BLE001
        if not is_fake:
            raise HardValidationFailed(f"Delta Draft 提取失败：{exc}，请重试") from exc
        parsed = fallback

    raw_items = parsed.get("delta_draft") if isinstance(parsed, dict) else None
    raw_items = [item for item in (raw_items or []) if isinstance(item, dict)]
    unresolved = [
        item for item in (parsed.get("unresolved_changes") or []) if isinstance(item, dict)
    ]

    async with transaction(session):
        draft = await fetch_one(
            session,
            """
            INSERT INTO delta_drafts
                (project_id, chapter_id, chapter_version, branch_no, loop_iteration,
                 expected_state_version, status, source_spec_id, unresolved_changes,
                 idempotency_key, created_by)
            VALUES
                (:pid, :cid, 1, :branch, :loop, :version, 'draft', :spec_id,
                 CAST(:unresolved AS JSONB), :key, :uid)
            RETURNING *
            """,
            pid=project_id,
            cid=chapter_id,
            branch=int((project or {}).get("current_branch") or 1),
            loop=int((project or {}).get("current_loop") or 1),
            version=expected_version,
            spec_id=(spec or {}).get("id"),
            unresolved=json_dumps(unresolved),
            key=idempotency_key,
            uid=user_id,
        )
        items: list[dict[str, Any]] = []
        for index, raw in enumerate(raw_items[:50]):
            mapped = await _normalize_item(session, project_id, raw, index)
            if mapped is None:
                continue
            row = await fetch_one(
                session,
                """
                INSERT INTO delta_draft_items
                    (project_id, draft_id, seq, subject_entity_id, subject_entity_type,
                     state_domain, state_path, operation, before_value, after_value,
                     cause_description, source_scene_ref, source_beat_ref,
                     must_present, status)
                VALUES
                    (:pid, :draft, :seq, :entity, :entity_type, :domain, :path,
                     :operation, CAST(:before AS JSONB), CAST(:after AS JSONB),
                     :cause, :scene_ref, :beat_ref, :must_present, 'proposed')
                RETURNING *
                """,
                pid=project_id,
                draft=str(draft["id"]),
                seq=index + 1,
                entity=mapped["subject_entity_id"],
                entity_type=mapped["subject_entity_type"],
                domain=mapped["state_domain"],
                path=mapped["state_path"],
                operation=mapped["operation"],
                before=json_dumps(mapped["before_value"]) if mapped["before_value"] is not None else None,
                after=json_dumps(mapped["after_value"]),
                cause=mapped["cause_description"],
                scene_ref=mapped["source_scene_ref"],
                beat_ref=mapped["source_beat_ref"],
                must_present=mapped["must_present"],
            )
            items.append(row)

    # 校验在事务外跑：失败不回滚草案，作者仍能看到问题所在。
    result = await validation.validate_delta_draft(
        session,
        project_id,
        draft_id=str(draft["id"]),
        chapter_id=chapter_id,
        expected_state_version=expected_version,
        items=items,
        chapter_text=chapter_text,
        draft_status="draft",
    )
    await session.execute(
        text(
            "UPDATE delta_drafts SET validation_run_id = :rid, updated_at = now() WHERE id = :did"
        ),
        {"rid": result["id"], "did": str(draft["id"])},
    )
    await session.commit()

    return {
        "draft": _draft_view(draft, items),
        "validation": result,
        # 来源按**谁产出了这份草案**标，不按「有没有条目」标：模型如实说
        # "这章没有可提取的状态变化"时把它写成 fallback，会让作者以为系统编了东西。
        "source": "fallback" if is_fake else "model",
    }


async def _normalize_item(
    session: AsyncSession,
    project_id: str,
    raw: dict[str, Any],
    index: int,
) -> dict[str, Any] | None:
    domain_raw = str(raw.get("state_domain") or raw.get("subject_entity_type") or "").strip().lower()
    domain = _DOMAIN_ALIASES.get(domain_raw)
    if not domain:
        return None
    operation = _OP_ALIASES.get(str(raw.get("operation") or "update").strip().lower(), "update")
    state_path = str(raw.get("state_path") or raw.get("field") or "status").strip()[:160]
    entity_id = raw.get("subject_entity_id")
    if not entity_id:
        return None
    before = await _current_value(session, project_id, domain, str(entity_id), state_path)
    return {
        "subject_entity_id": str(entity_id),
        "subject_entity_type": domain,
        "state_domain": domain,
        "state_path": operation if domain in _OPERATION_AS_FIELD else state_path,
        "operation": operation,
        "before_value": before,
        "after_value": raw.get("after_value"),
        "cause_description": str(raw.get("cause_description") or "").strip()[:500] or None,
        "source_scene_ref": str(raw.get("source_scene_ref") or "scene_1")[:80],
        "source_beat_ref": str(raw.get("source_beat_ref") or f"beat_{index + 1}")[:80],
        "must_present": bool(raw.get("must_present", True)),
    }


async def _current_value(
    session: AsyncSession,
    project_id: str,
    domain: str,
    entity_id: str,
    state_path: str,
) -> Any:
    """读取旧值。只覆盖能确定性读到的字段；读不到就返回 None（不编）。"""
    table_column = {
        "character": ("characters", state_path),
        "goal": ("goals", state_path),
        "thread": ("plot_threads", "state" if state_path == "state" else "progress"),
    }.get(domain)
    if not table_column:
        return None
    table, column = table_column
    if column not in {
        "status",
        "current_goal",
        "emotion",
        "current_emotion",
        "progress",
        "state",
    }:
        return None
    row = await fetch_one(
        session,
        f"SELECT {column} AS value FROM {table} WHERE project_id = :pid AND id = :eid",
        pid=project_id,
        eid=entity_id,
    )
    return (row or {}).get("value")


def _draft_view(draft: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(draft["id"]),
        "chapter_id": str(draft.get("chapter_id") or ""),
        "status": draft["status"],
        "expected_state_version": int(draft["expected_state_version"]),
        "branch_no": int(draft["branch_no"]),
        "loop_iteration": int(draft["loop_iteration"]),
        "unresolved_changes": draft.get("unresolved_changes") or [],
        "items": [
            {
                "id": str(item["id"]),
                "seq": int(item["seq"]),
                "subject_entity_id": str(item.get("subject_entity_id") or ""),
                "subject_entity_type": item.get("subject_entity_type"),
                "state_domain": item["state_domain"],
                "state_path": item["state_path"],
                "operation": item["operation"],
                "before_value": item.get("before_value"),
                "after_value": item.get("after_value"),
                "cause_description": item.get("cause_description"),
                "must_present": item["must_present"],
                "status": item["status"],
            }
            for item in items
        ],
    }


async def get_draft(session: AsyncSession, project_id: str, draft_id: str) -> dict[str, Any]:
    draft = await fetch_one(
        session,
        "SELECT * FROM delta_drafts WHERE project_id = :pid AND id = :did",
        pid=project_id,
        did=draft_id,
    )
    if not draft:
        raise NotFound("delta draft not found", details={"draft_id": draft_id})
    items = await fetch_all(
        session,
        "SELECT * FROM delta_draft_items WHERE draft_id = :did ORDER BY seq",
        did=draft_id,
    )
    return _draft_view(draft, items)


async def update_draft_items(
    session: AsyncSession,
    project_id: str,
    draft_id: str,
    *,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """作者逐条编辑：允许删条目、改 after_value、取消 must_present。"""
    async with transaction(session):
        await session.execute(
            text("DELETE FROM delta_draft_items WHERE draft_id = :did"),
            {"did": draft_id},
        )
        for index, item in enumerate(items):
            raw = await _normalize_item(session, project_id, item, index)
            if raw is None:
                continue
            await session.execute(
                text(
                    """
                    INSERT INTO delta_draft_items
                        (project_id, draft_id, seq, subject_entity_id, subject_entity_type,
                         state_domain, state_path, operation, before_value, after_value,
                         cause_description, source_scene_ref, source_beat_ref,
                         must_present, status)
                    VALUES
                        (:pid, :draft, :seq, :entity, :entity_type, :domain, :path,
                         :operation, CAST(:before AS JSONB), CAST(:after AS JSONB),
                         :cause, :scene_ref, :beat_ref, :must_present, 'approved')
                    """
                ),
                {
                    "pid": project_id,
                    "draft": draft_id,
                    "seq": index + 1,
                    "entity": raw["subject_entity_id"],
                    "entity_type": raw["subject_entity_type"],
                    "domain": raw["state_domain"],
                    "path": raw["state_path"],
                    "operation": raw["operation"],
                    "before": json_dumps(raw["before_value"])
                    if raw["before_value"] is not None
                    else None,
                    "after": json_dumps(raw["after_value"]),
                    "cause": raw["cause_description"],
                    "scene_ref": raw["source_scene_ref"],
                    "beat_ref": raw["source_beat_ref"],
                    "must_present": raw["must_present"],
                },
            )
        await session.execute(
            text(
                "UPDATE delta_drafts SET status = 'approved', updated_at = now() WHERE id = :did"
            ),
            {"did": draft_id},
        )
    return await get_draft(session, project_id, draft_id)


async def approve_draft(
    session: AsyncSession, project_id: str, draft_id: str
) -> dict[str, Any]:
    async with transaction(session):
        row = await fetch_one(
            session,
            "SELECT status FROM delta_drafts WHERE project_id = :pid AND id = :did FOR UPDATE",
            pid=project_id,
            did=draft_id,
        )
        if not row:
            raise NotFound("delta draft not found", details={"draft_id": draft_id})
        if row["status"] == "committed":
            raise Conflict("草案已经提交", details={"draft_id": draft_id})
        await session.execute(
            text(
                """
                UPDATE delta_drafts SET status = 'approved', updated_at = now()
                WHERE id = :did
                """
            ),
            {"did": draft_id},
        )
        await session.execute(
            text(
                """
                UPDATE delta_draft_items SET status = 'approved'
                WHERE draft_id = :did AND status = 'proposed'
                """
            ),
            {"did": draft_id},
        )
    return await get_draft(session, project_id, draft_id)


def _to_delta_item(item: dict[str, Any]) -> DeltaItemIn:
    domain = str(item["state_domain"])
    field = str(item["state_path"])
    return DeltaItemIn(
        seq=int(item["seq"]),
        entity_type=domain,  # type: ignore[arg-type] - 已由 DB CHECK 约束
        entity_id=item.get("subject_entity_id"),
        field=field,
        from_value=item.get("_commit_from"),
        to_value=item.get("after_value"),
        reason=item.get("cause_description"),
        must_present=bool(item.get("must_present", True)),
    )


async def commit_draft(
    session: AsyncSession,
    project_id: str,
    draft_id: str,
    *,
    user_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """把已批准的草案提交为 Canon。

    步骤：校验 → 乐观锁 → 复用 `commit_delta` → 写事件/提交记录 → 派生层刷新。
    任何一步失败都不留下半截状态。
    """
    draft = await fetch_one(
        session,
        "SELECT * FROM delta_drafts WHERE project_id = :pid AND id = :did",
        pid=project_id,
        did=draft_id,
    )
    if not draft:
        raise NotFound("delta draft not found", details={"draft_id": draft_id})
    if draft["status"] == "committed":
        return await _committed_result(session, project_id, draft_id)
    if draft["status"] != "approved":
        raise Conflict(
            "草案尚未批准，不能提交", details={"draft_id": draft_id, "status": draft["status"]}
        )

    items = await fetch_all(
        session,
        "SELECT * FROM delta_draft_items WHERE draft_id = :did ORDER BY seq",
        did=draft_id,
    )
    if not items:
        raise HardValidationFailed("草案没有可提交的明细", details={"draft_id": draft_id})

    chapter_id = str(draft["chapter_id"])
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})

    review = await validation.validate_delta_draft(
        session,
        project_id,
        draft_id=draft_id,
        chapter_id=chapter_id,
        expected_state_version=int(draft["expected_state_version"]),
        items=items,
    )
    if review["blocking_issue_ids"]:
        raise HardValidationFailed(
            "提交被确定性校验拦截",
            details={
                "validation_id": review["id"],
                "blocking_issue_ids": review["blocking_issue_ids"],
                "issues": [
                    issue
                    for issue in review["issues"]
                    if issue["id"] in review["blocking_issue_ids"]
                    or issue["issue_id"] in review["blocking_issue_ids"]
                ],
            },
        )

    for item in items:
        item["_commit_from"] = await _current_value(
            session,
            project_id,
            str(item["state_domain"]),
            str(item.get("subject_entity_id") or ""),
            str(item["state_path"]),
        )

    draft_model = DeltaDraft(
        source="system_auto",
        chapter_id=chapter_id,
        summary=(items[0].get("cause_description") or f"第 {chapter['chapter_no']} 章状态变化")[:500],
        items=[_to_delta_item(item) for item in items],
        user_custom_input=None,
    )
    result = await state_service.commit_delta(
        session,
        project_id,
        draft_model,
        user_id=user_id,
        expected_state_version=int(draft["expected_state_version"]),
        idempotency_key=idempotency_key or f"draft:{draft_id}",
        event_kind="fact",
    )

    # 提交成功：写事件、提交证据、推进派生层。全部在同一个事务里。
    async with transaction(session):
        delta_item_rows = await fetch_all(
            session,
            "SELECT id, entity_type, field, to_value, reason FROM delta_items WHERE delta_id = :did",
            did=str(result.delta_id),
        )
        event = await canon.event_from_items(
            session,
            project_id,
            chapter_no=int(chapter["chapter_no"]),
            chapter_id=chapter_id,
            items=[
                {
                    "state_domain": row["entity_type"],
                    "state_path": row["field"],
                    "after_value": row["to_value"],
                    "cause_description": row["reason"],
                }
                for row in delta_item_rows
            ],
            delta_item_ids=[str(row["id"]) for row in delta_item_rows],
            branch_no=int(draft["branch_no"]),
            loop_iteration=int(draft["loop_iteration"]),
        )
        if event:
            await canon.apply_knowledge_changes(
                session,
                project_id,
                chapter_no=int(chapter["chapter_no"]),
                changes=event.get("knowledge_changes") or [],
            )
        await session.execute(
            text(
                """
                UPDATE delta_drafts
                SET status = 'committed', committed_delta_id = :delta, updated_at = now()
                WHERE id = :did
                """
            ),
            {"delta": str(result.delta_id), "did": draft_id},
        )
        await fetch_one(
            session,
            """
            INSERT INTO canon_commits
                (project_id, chapter_id, chapter_version, branch_no, loop_iteration,
                 expected_state_version, resulting_state_version, draft_id, delta_id,
                 canon_event_ids, validation_run_id, idempotency_key, committed_by)
            VALUES
                (:pid, :cid, 1, :branch, :loop, :expected, :resulting, :draft,
                 :delta, CAST(:events AS JSONB), :validation, :key, :uid)
            RETURNING id
            """,
            pid=project_id,
            cid=chapter_id,
            branch=int(draft["branch_no"]),
            loop=int(draft["loop_iteration"]),
            expected=int(draft["expected_state_version"]),
            resulting=int(result.state_version),
            draft=draft_id,
            delta=str(result.delta_id),
            events=json_dumps([str(event["id"])] if event else []),
            validation=review["id"],
            key=idempotency_key or f"draft:{draft_id}",
            uid=user_id,
        )

    # 派生层失败不阻断提交（方案 §10.2 / §18.19）。
    try:
        from app.services.arch_v2 import foreshadow_manager, narrative, provenance

        await foreshadow_manager.refresh_from_commit(session, project_id, draft_id=draft_id)
        await narrative.recompute(
            session, project_id, state_version=int(result.state_version)
        )
        await provenance.revalidate(
            session,
            project_id,
            target_object_type="canon_event",
            target_object_id=None,
            target_version=int(chapter["chapter_no"]),
            reason="提交后事实已更新",
        )
    except Exception:
        logger.warning("提交后派生层刷新失败，索引将在下次重建时补齐", exc_info=True)

    return {
        "draft_id": draft_id,
        "delta_id": str(result.delta_id),
        "state_version": int(result.state_version),
        "event_id": str(event["id"]) if event else None,
        "validation_id": review["id"],
        "status": "committed",
    }


async def _committed_result(
    session: AsyncSession, project_id: str, draft_id: str
) -> dict[str, Any]:
    commit = await fetch_one(
        session,
        "SELECT * FROM canon_commits WHERE project_id = :pid AND draft_id = :did",
        pid=project_id,
        did=draft_id,
    )
    if not commit:
        return {"draft_id": draft_id, "status": "committed", "delta_id": None}
    return {
        "draft_id": draft_id,
        "delta_id": str(commit["delta_id"] or ""),
        "state_version": int(commit["resulting_state_version"]),
        "event_id": (commit["canon_event_ids"] or [None])[0],
        "validation_id": str(commit["validation_run_id"] or ""),
        "status": "committed",
        "idempotent_replay": True,
    }


def _fallback_delta(spec: dict[str, Any]) -> dict[str, Any]:
    """没有模型时：把 ChapterSpec 里显式的 changes 原样转成草案。"""
    items: list[dict[str, Any]] = []
    for scene in (spec.get("scenes") or []):
        for beat in (scene.get("beats") or []):
            for change in (beat.get("changes") or []):
                if not isinstance(change, dict):
                    continue
                items.append(
                    {
                        "delta_key": f"delta_{len(items) + 1}",
                        "subject_entity_id": change.get("entity_id"),
                        "subject_entity_type": change.get("domain"),
                        "state_domain": change.get("domain"),
                        "state_path": change.get("path"),
                        "operation": change.get("operation") or "update",
                        "after_value": change.get("value"),
                        "cause_description": beat.get("description"),
                        "source_scene_ref": scene.get("scene_key"),
                        "source_beat_ref": beat.get("beat_key"),
                        "must_present": True,
                    }
                )
    return {"delta_draft": items, "knowledge_deltas": [], "unresolved_changes": []}
