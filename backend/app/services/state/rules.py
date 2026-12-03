from __future__ import annotations

from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one
from app.services.common import int_or_none, number_or_none, uuid_or_none
from app.services.state.field_dictionary import ENTITY_TABLE, PROJECT_KEYED_ENTITIES
from app.services.state.value_shape import coerce_value

RULE_TYPES = {
    "character_alive",
    "character_knows",
    "thread_open",
    "item_available",
    "timeline_order",
    "ability_ceiling",
    "resource_conservation",
    "foreshadow_window",
}

# ActionContract speaks in reader-facing entity names; the projection names come
# from field_dictionary.ENTITY_TABLE. Only genuinely extra names are added here,
# so adding an entity type stays a one-file change.
CONTRACT_ENTITY_TABLES = {**ENTITY_TABLE, "item": "items"}


def _violation(rule: str, message: str, **details: Any) -> dict[str, Any]:
    return {"rule": rule, "message": message, "details": details}


async def _fetch_in(
    session: AsyncSession, sql: str, ids: list[str], **params: Any
) -> list[dict[str, Any]]:
    """Run one `IN (:ids)` query instead of one query per id (M1 §7).

    **非 UUID 的 id 在这里被丢掉，不发给 Postgres。** 这些 id 全部来自模型
    输出，而模型逐字复制 UUID 并不可靠（实测会把两个 id 的前后半段拼起来）。
    直接绑定会让 asyncpg 在参数校验阶段抛 `invalid UUID ...`，SQLAlchemy 包成
    `DBAPIError`，整个请求 500——作者只看到「服务内部错误」。

    丢掉之后，调用方原本的「查不到就是违规」逻辑自然生效：这个 id 指向不存在
    的实体，本来就该判 `not found`，而不是把接口炸掉。
    """
    if not ids:
        return []
    valid = [uid for uid in (uuid_or_none(i) for i in ids) if uid]
    if not valid:
        return []
    stmt = text(sql).bindparams(bindparam("ids", expanding=True))
    result = await session.execute(stmt, {"ids": valid, **params})
    return [dict(row) for row in result.mappings().all()]


async def validate_action_contract(
    session: AsyncSession,
    project_id: str,
    contract: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    contract = contract or {}

    # --- actors: one preload, then pure in-memory checks -------------------
    actor_ids = [str(a) for a in (contract.get("actors") or []) if a]
    if actor_ids:
        actors = {
            str(row["id"]): row
            for row in await _fetch_in(
                session,
                "SELECT id, name, status FROM characters "
                "WHERE project_id = :pid AND id IN :ids",
                actor_ids,
                pid=project_id,
            )
        }
        for actor in actor_ids:
            row = actors.get(actor)
            if not row:
                violations.append(_violation("character_alive", "actor not found", actor=actor))
            elif row["status"] != "alive":
                violations.append(
                    _violation(
                        "character_alive",
                        f"{row['name']} is {row['status']} and cannot act",
                        actor=actor,
                    )
                )

    # --- required_knowledge: one preload keyed by (character, fact_key) ---
    knowledge_reqs = [
        req for req in (contract.get("required_knowledge") or []) if isinstance(req, dict)
    ]
    knowledge_ids = [str(req.get("character_id")) for req in knowledge_reqs if req.get("fact_key")]
    known: set[tuple[str, str]] = set()
    if knowledge_ids:
        rows = await _fetch_in(
            session,
            "SELECT character_id, fact_key FROM character_knowledge "
            "WHERE project_id = :pid AND character_id IN :ids",
            knowledge_ids,
            pid=project_id,
        )
        known = {(str(r["character_id"]), str(r["fact_key"])) for r in rows}
    for req in knowledge_reqs:
        character_id = str(req.get("character_id"))
        fact_key = req.get("fact_key")
        if not fact_key:
            violations.append(
                _violation("character_knows", "required_knowledge missing fact_key")
            )
            continue
        if (character_id, str(fact_key)) not in known:
            violations.append(
                _violation(
                    "character_knows",
                    f"character {character_id} does not know {fact_key}",
                    character_id=character_id,
                    fact_key=fact_key,
                )
            )

    # --- referenced_threads: one preload ---------------------------------
    thread_ids = [str(t) for t in (contract.get("referenced_threads") or []) if t]
    if thread_ids:
        threads = {
            str(row["id"]): row
            for row in await _fetch_in(
                session,
                "SELECT id, name, state FROM plot_threads "
                "WHERE project_id = :pid AND id IN :ids",
                thread_ids,
                pid=project_id,
            )
        }
        for thread_id in thread_ids:
            row = threads.get(thread_id)
            if not row:
                violations.append(
                    _violation("thread_open", "thread not found", thread_id=thread_id)
                )
            elif row["state"] in {"closed", "abandoned"}:
                violations.append(
                    _violation(
                        "thread_open",
                        f"thread {row['name']} is {row['state']}",
                        thread_id=thread_id,
                    )
                )

    # --- target_entities: one preload per entity type ---------------------
    by_type: dict[str, list[str]] = {}
    for target in contract.get("target_entities") or []:
        raw_type = str((target or {}).get("type"))
        if raw_type not in CONTRACT_ENTITY_TABLES:
            violations.append(
                _violation(
                    "entity_ref",
                    "unknown target entity type",
                    target=target,
                    entity_type=raw_type,
                )
            )
            continue
        if raw_type in PROJECT_KEYED_ENTITIES:
            # 单例实体（`world`）按 project_id 定位，压根没有「某一个 id」可引用。
            # 模型写 `{"type":"world","id":"g3"}` 时，那个 id 是它猜的代号；拿它
            # 去查 world_runtime_state 必然查不到，于是一个「让世界威胁等级上升」这种
            # 完全合法的选项会被判成实体不存在。存在性在项目层面判一次就够。
            by_type.setdefault(raw_type, [])
            continue
        if not (target or {}).get("id"):
            violations.append(
                _violation(
                    "entity_ref",
                    "target entity is missing id",
                    target=target,
                    entity_type=raw_type,
                )
            )
            continue
        by_type.setdefault(raw_type, []).append(str(target["id"]))

    for entity_type, entity_ids in by_type.items():
        table = CONTRACT_ENTITY_TABLES[entity_type]
        if entity_type in PROJECT_KEYED_ENTITIES:
            exists = await fetch_one(
                session,
                f"SELECT 1 AS ok FROM {table} WHERE project_id = :pid LIMIT 1",
                pid=project_id,
            )
            if not exists:
                violations.append(
                    _violation(
                        "entity_ref",
                        f"project has no {entity_type}",
                        entity_type=entity_type,
                    )
                )
            continue
        rows = await _fetch_in(
            session,
            f"SELECT id FROM {table} WHERE project_id = :pid AND id IN :ids",
            entity_ids,
            pid=project_id,
        )
        found = {str(row["id"]) for row in rows}
        for entity_id in entity_ids:
            if entity_id not in found:
                violations.append(
                    _violation(
                        "entity_ref",
                        "target entity not in project",
                        entity_type=entity_type,
                        entity_id=entity_id,
                    )
                )

    # --- rule_refs: pure in-memory check ---------------------------------
    for rule in contract.get("rule_refs") or []:
        if rule not in RULE_TYPES:
            violations.append(
                _violation(
                    "contract",
                    f"unknown rule type: {rule}",
                    rule_ref=rule,
                    known_rules=sorted(RULE_TYPES),
                )
            )

    return violations


async def validate_items(
    session: AsyncSession,
    project_id: str,
    items: list[dict[str, Any]],
    chapter_no: int,
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []

    for item in items:
        et = item["entity_type"]
        field = item["field"]
        raw_value = item.get("to_value")
        # 只有对象才能当「可选参数」读。标量原样留着会在下面的 `.get()` 上抛
        # AttributeError，表现为提交时 500；形状问题交给各字段自己的显式检查。
        to_value = raw_value if isinstance(raw_value, dict) else {}

        # 模型边界（`director._normalize_items`）已经把「只给了一句人话」的
        # knowledge 项补成 `{fact, fact_key}`。走到这里还缺字段，说明形状真的
        # 不对——在提交前用中文说清楚，而不是等 projector 抛
        # `knowledge/add requires to_value.fact_key`（2026-11-01 线上）。
        if (
            et == "knowledge"
            and field == "add"
            and not (to_value.get("fact") and to_value.get("fact_key"))
        ):
            violations.append(
                _violation(
                    "knowledge_shape",
                    "knowledge.add 的 to_value 必须是 {fact, fact_key} 对象",
                    got=type(raw_value).__name__,
                    value=str(raw_value)[:80],
                )
            )

        # `plot_threads.progress` 是 NUMERIC(4,3)+CHECK 0~1，`goals.progress` 是
        # NUMERIC(5,2)。模型写一句「高」或者一个对象时，asyncpg 报的是
        # `invalid input syntax for type numeric` → DBAPIError → 500。量纲换算在
        # 边界与提交处做完了，走到这里还不是数字，说明这一项真的没法落库。
        if (
            field in {"progress", "structural_progress"}
            and et in {"thread", "goal"}
            and number_or_none(raw_value) is None
        ):
            violations.append(
                _violation(
                    "progress_shape",
                    "progress 必须是数字（剧情线 0~1，目标 0~100）",
                    entity_type=et,
                    got=type(raw_value).__name__,
                    value=str(raw_value)[:80],
                )
            )

        # 值形状契约（`state/value_shape.py`）：列长度、整数范围。
        # 提交边界（`_validate_draft`）已经收敛过一次；这里再查一遍，是为了
        # 让「绕过 `_validate_draft` 的调用方」（重放、修复脚本、测试）也拿到
        # 同一条可读的中文 422，而不是让 asyncpg 把 `value too long` 包成 500。
        _, shape_problems = coerce_value(et, field, raw_value)
        for problem in shape_problems:
            violations.append(
                _violation(
                    "value_shape",
                    str(problem["message"]),
                    entity_type=et,
                    field=field,
                    value=problem.get("value"),
                )
            )

        if et == "timeline" and field == "add_event":
            sort = to_value.get("story_time_sort")
            sort_int = int_or_none(sort)
            if sort is not None and sort_int is None:
                # `int("第9000位")` 会抛 ValueError，被事务包成 500；这里先说清楚。
                violations.append(
                    _violation(
                        "timeline_shape",
                        "story_time_sort 必须是整数",
                        got=type(sort).__name__,
                        value=str(sort)[:80],
                    )
                )
            elif sort_int is not None:
                row = await fetch_one(
                    session,
                    """
                    SELECT MAX(story_time_sort) AS max_sort
                    FROM timeline_events
                    WHERE project_id = :pid AND loop_iteration = :loop
                    """,
                    pid=project_id,
                    loop=int_or_none(to_value.get("loop_iteration")) or 1,
                )
                if row and row["max_sort"] is not None and sort_int < int(row["max_sort"]):
                    violations.append(
                        _violation(
                            "timeline_order",
                            "new event is earlier than an existing event",
                            story_time_sort=sort,
                            max_sort=row["max_sort"],
                        )
                    )

        if et == "item_holding" and field in {"use", "lose", "destroy", "transfer"}:
            entity_id = str(item.get("entity_id"))
            # 非 UUID 直接判「找不到」，不要绑进 SQL（见 `_fetch_in`）。
            row = None
            if uuid_or_none(entity_id):
                row = await fetch_one(
                    session,
                    """
                    SELECT id, quantity FROM item_holdings
                    WHERE project_id = :pid AND id = :id
                    """,
                    pid=project_id,
                    id=uuid_or_none(entity_id),
                )
            if not row:
                violations.append(
                    _violation("item_available", "holding not found", holding_id=entity_id)
                )
            else:
                need = int(to_value.get("quantity", 1))
                if int(row["quantity"]) < need:
                    violations.append(
                        _violation(
                            "item_available",
                            "insufficient quantity",
                            holding_id=entity_id,
                            available=row["quantity"],
                            required=need,
                        )
                    )

        if et == "foreshadow" and field == "reveal":
            entity_id = str(item.get("entity_id"))
            row = None
            if uuid_or_none(entity_id):
                row = await fetch_one(
                    session,
                    """
                    SELECT id, content, reveal_window_start, reveal_window_end
                    FROM foreshadows WHERE project_id = :pid AND id = :id
                    """,
                    pid=project_id,
                    id=uuid_or_none(entity_id),
                )
            if row:
                start = row["reveal_window_start"]
                end = row["reveal_window_end"]
                if start is not None and chapter_no < int(start):
                    violations.append(
                        _violation(
                            "foreshadow_window",
                            "reveal is before its window",
                            foreshadow_id=entity_id,
                            chapter_no=chapter_no,
                            window_start=start,
                        )
                    )
                if end is not None and chapter_no > int(end):
                    violations.append(
                        _violation(
                            "foreshadow_window",
                            "reveal is after its window",
                            foreshadow_id=entity_id,
                            chapter_no=chapter_no,
                            window_end=end,
                        )
                    )

        # 能力上限：`time_rewind_used` 从角色级插件状态里读。文档口径是
        # `character.plugin_data.*`，旧明细写的是 `character.power_state`。
        rewinds = None
        if et == "character":
            if field == "plugin_data.time_rewind_used":
                rewinds = raw_value
            elif field == "power_state" and isinstance(raw_value, dict):
                rewinds = raw_value.get("time_rewind_used")
        if rewinds is not None:
            # 能力上限是运行时策略（可被作者按项目调整），不属于 Bible 内容；
            # Bible 里的 `power_system` 只描述机制，不描述「本局允许几次」。
            world = await fetch_one(
                session,
                "SELECT plugin_state FROM world_runtime_state WHERE project_id = :pid",
                pid=project_id,
            )
            ceilings = ((world or {}).get("plugin_state") or {}).get("power_ceilings") or {}
            ceiling = int(ceilings.get("time_rewind", 3))
            if int(rewinds) > int(ceiling):
                violations.append(
                    _violation(
                        "ability_ceiling",
                        "time rewind exceeds ceiling",
                        used=rewinds,
                        ceiling=ceiling,
                    )
                )

        if (
            et == "item_holding"
            and field == "gain"
            and int(to_value.get("quantity", 1)) <= 0
        ):
            violations.append(
                _violation("resource_conservation", "gain quantity must be positive")
            )

    return violations
