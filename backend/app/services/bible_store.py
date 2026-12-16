"""Story Bible v3 的唯一存储层。

设计要点（对应《Story Bible 详细设计方案》方案 B）：

* 权威 = `bibles`（主表，一行一个版本）+ 9 张 `bible_*` 实体表；
* 版本隔离 = 每个版本一行主表，实体行通过 `bible_id` 归属该版本；
* 回溯 = 确认时把聚合结果冻结进 `bibles.snapshot_json`，永不修改；
* 作者保护 = 每行 `field_sources` 记录 `user_input` / `user_edited`，扩写与
  重跑不会覆盖它们；
* 下游兼容 = `BibleAggregate.to_legacy_dict()` + `load_document()`，闸门、提示词
  裁剪、Genesis、Contract 编译拿到的仍是旧形状，不必同步重写。

本模块不依赖 `document_envelope`，避免循环导入：信封层在 `doc_type == "bible"`
时反过来调用这里。
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Literal, Sequence, Union, get_args, get_origin

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.bible_v3 import (
    BIBLE_MODULES,
    BibleAggregate,
    BibleCharacter,
    BibleFaction,
    BibleItem,
    BibleLocation,
    BibleMystery,
    BiblePowerSystem,
    BibleRelationship,
    BibleRule,
    BibleWorld,
    CharacterBackground,
    CivilizationInfo,
    EnvironmentInfo,
    EraInfo,
    MODULE_ID_FIELD,
    MODULE_MODELS,
    OpenDecision,
    PowerTierV3,
    SpatialStructure,
    StructureInfo,
    VoiceProfileV3,
)
from app.schemas.roles import ROLE_TIER_VALUES
from app.services.bible_spec import SPEC_VERSION, module_status_of, phase_of_aggregate
from app.services.common import json_dumps, transaction

logger = logging.getLogger("noveldirector.bible_store")

__all__ = [
    "apply_legacy_document",
    "assert_spec_ready",
    "confirm_bible",
    "copy_to_draft",
    "create_bible",
    "current_bible",
    "delete_version",
    "discard_draft",
    "envelope_version",
    "flatten_paths",
    "from_legacy_document",
    "get_bible",
    "get_bible_by_id",
    "get_working_bible",
    "load_document",
    "migrate_legacy_bibles",
    "open_generation_bible",
    "replace_module",
    "save_envelope",
    "set_field_sources",
    "set_module_status",
    "set_table_fields",
    "snapshot_of",
    "sync_field_sources",
    "sync_pointer",
    "upsert_entities",
    "write_legacy_document",
]

#: 这些列在库里是 JSONB。列名在 9 张表里语义一致，所以用一张全局集合维护。
_JSON_COLUMNS = frozenset({
    "era", "environment", "civilization", "spatial_structure",
    "limitations", "conditions", "effects", "exceptions", "related_rule_ids",
    "benefits_or_uses", "limitations_and_costs", "tier_system", "hard_rules",
    "background", "stable_traits", "initial_abilities_or_skills", "voice_profile",
    "structure", "methods", "stable_features", "access_conditions",
    "connected_location_ids", "usage_conditions", "reveal_plan", "must_hide_until_reveal",
})

#: 同名列在不同表里类型不同的例外。
#:
#: `characters.background` 是 `{origin, key_history}` 的 JSONB；`worlds.background`
#: 是一段人类可读的历史成因文本（TEXT）。全局集合分不清表，会把一段中文当
#: JSON 去 `CAST(... AS jsonb)`，写库直接失败。
_TEXT_COLUMNS: frozenset[tuple[str, str]] = frozenset({
    ("worlds", "background"),
    ("worlds", "setting"),
})


def _is_json_column(module: str, column: str) -> bool:
    return column in _JSON_COLUMNS and (module, column) not in _TEXT_COLUMNS

#: 模块 -> 实体表名。
_TABLE = {
    "worlds": "bible_worlds",
    "rules": "bible_rules",
    "power_systems": "bible_power_systems",
    "characters": "bible_characters",
    "relationships": "bible_relationships",
    "factions": "bible_factions",
    "locations": "bible_locations",
    "items": "bible_items",
    "mysteries": "bible_mysteries",
}

_ORDER_SQL = {
    "worlds": "world_id",
    "rules": "rule_id",
    "power_systems": "system_id",
    "characters": "character_id",
    "relationships": "relationship_id",
    "factions": "faction_id",
    "locations": "location_id",
    "items": "item_id",
    "mysteries": "mystery_id",
}


def _columns(module: str) -> list[str]:
    """该模块要落库的列（Pydantic 字段名，去掉只在内存里用的 field_sources）。"""
    return [name for name in MODULE_MODELS[module].model_fields if name != "field_sources"]


#: 允许由模型推导的枚举兜底值，避免模型给了一个陌生枚举就整行写失败。
_ENUM_FALLBACK = {
    "role_tier": "supporting",
    "narrative_anchor": "recurring",
    "world_type": "other",
    "domain": "other",
    "scope": "universal",
    "category": "other",
    "item_type": "artifact",
    "reveal_stage": "mid",
}


def _derive_anchor(character: BibleCharacter) -> str:
    if character.narrative_anchor and character.narrative_anchor != "recurring":
        return character.narrative_anchor
    if character.role_tier in ("protagonist", "primary_support", "key_partner"):
        return "core"
    if character.role_tier == "antagonist":
        return "recurring"
    return "background"


#: 每张实体表的 varchar(n) 上限，按表名缓存（见 `_text_limits`）。
_TEXT_LIMITS: dict[str, dict[str, int]] = {}


async def _text_limits(session: AsyncSession, module: str) -> dict[str, int]:
    """该模块表里 `varchar(n)` 列的长度上限。

    自由文本字段（`faction_type` / `location_type` / `age` / `gender`）没有枚举
    约束，模型偶尔会往里塞一整句话，写库时直接
    「value too long for type character varying(64)」——一次审计请求 500，
    作者只看到「审计失败」，看不出是这个字段写长了。
    """
    table = _TABLE.get(module)
    if not table:
        return {}
    cached = _TEXT_LIMITS.get(table)
    if cached is not None:
        return cached
    rows = await fetch_all(
        session,
        """
        SELECT column_name, character_maximum_length AS n
        FROM information_schema.columns
        WHERE table_name = :t AND character_maximum_length IS NOT NULL
        """,
        t=table,
    )
    limits = {str(r["column_name"]): int(r["n"]) for r in rows if r.get("n")}
    # 空结果不缓存：表还没建/迁移没跑时会查到空集，缓存下来这个进程就再也不裁了。
    if limits:
        _TEXT_LIMITS[table] = limits
    return limits


def _clip_texts(values: dict[str, Any], limits: dict[str, int]) -> dict[str, Any]:
    """把超长的字符串截到列宽，而不是让整条写库失败。

    只裁字符数，不猜语义：真要说「类型字段不该是一句话」，那是映射和提示词的
    责任（`_LEGACY_FIELD_MAP` 里 `nature` 曾经就写错过），这里只兜住不 500。
    """
    if not limits:
        return values
    out: dict[str, Any] = {}
    for key, value in values.items():
        limit = limits.get(key)
        if isinstance(value, str) and limit and len(value) > limit:
            logger.warning(
                "bible_store: 字段 %s 超长(%d > %d)，已截断：%s…",
                key, len(value), limit, value[:20],
            )
            value = value[:limit]
        out[key] = value
    return out


def _row_values(module: str, model: Any) -> dict[str, Any]:
    dumped = model.model_dump(mode="json", exclude={"field_sources"})
    if module == "characters" and isinstance(model, BibleCharacter):
        dumped["narrative_anchor"] = _derive_anchor(model)
    out: dict[str, Any] = {}
    for column in _columns(module):
        value = dumped.get(column)
        if value is None:
            out[column] = None
            continue
        if _is_json_column(module, column):
            out[column] = json_dumps(value)
        else:
            out[column] = value
    return out


def _literal_options(annotation: Any) -> tuple[str, ...] | None:
    origin = get_origin(annotation)
    if origin is Union:
        for arg in get_args(annotation):
            found = _literal_options(arg)
            if found:
                return found
        return None
    if origin is Literal:
        return tuple(str(arg) for arg in get_args(annotation))
    return None


def _coerce_enums(module: str, payload: dict[str, Any]) -> dict[str, Any]:
    """把不在枚举里的值收敛到兜底档，避免一行脏数据让整份 Bible 读不出来。"""
    model = MODULE_MODELS[module]
    for field_name in list(payload):
        field = model.model_fields.get(field_name)
        if field is None:
            continue
        options = _literal_options(field.annotation)
        if not options:
            continue
        value = payload[field_name]
        if value is None:
            continue
        if str(value) not in options:
            payload[field_name] = _ENUM_FALLBACK.get(field_name, options[0])
    return payload


def _row_to_model(module: str, row: dict[str, Any]) -> Any:
    model = MODULE_MODELS[module]
    payload = {name: row.get(name) for name in _columns(module)}
    payload = {key: value for key, value in payload.items() if value is not None}
    payload = _coerce_enums(module, payload)
    return model.model_validate(payload)


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
async def _read_main(session: AsyncSession, project_id: str, version: int | None) -> dict[str, Any] | None:
    if version is None:
        return await fetch_one(
            session,
            """
            SELECT * FROM bibles
             WHERE project_id = :pid
             ORDER BY version DESC LIMIT 1
            """,
            pid=project_id,
        )
    return await fetch_one(
        session,
        "SELECT * FROM bibles WHERE project_id = :pid AND version = :ver",
        pid=project_id,
        ver=version,
    )


async def get_bible(
    session: AsyncSession, project_id: str, version: int | None = None
) -> BibleAggregate | None:
    """按项目（可选指定版本）读一份完整 Bible。"""
    main = await _read_main(session, project_id, version)
    if not main:
        return None
    return await _aggregate_from_main(session, main)


async def get_bible_by_id(session: AsyncSession, bible_id: str) -> BibleAggregate | None:
    """按主键读一份完整 Bible（生成管线内部使用）。"""
    main = await fetch_one(session, "SELECT * FROM bibles WHERE id = :bid", bid=bible_id)
    if not main:
        return None
    return await _aggregate_from_main(session, main)


def _reading_order(module: str, models: list[Any]) -> list[Any]:
    """模块内实体的阅读顺序。

    人物按 `role_tier` 的重要性排（顺序即 `RoleTier` 的声明顺序），而不是按
    `character_id` 的字母序：`char_key_partner` / `char_minor` 都排得比
    `char_protagonist` 靠前，作者打开人物页第一眼看到的不是主角。同一档位内
    仍按 ID，保证每次读到的顺序一致。其它模块没有「重要性」维度，保持原样。
    """
    if module != "characters":
        return models
    rank = {tier: index for index, tier in enumerate(ROLE_TIER_VALUES)}
    return sorted(
        models,
        key=lambda m: (rank.get(m.role_tier, len(rank)), m.character_id),
    )


async def _aggregate_from_main(session: AsyncSession, main: dict[str, Any]) -> BibleAggregate:
    bible_id = str(main["id"])
    payload: dict[str, Any] = {
        "id": bible_id,
        "project_id": str(main["project_id"]),
        "version": int(main["version"]),
        "lifecycle_status": main.get("lifecycle_status") or "draft",
        "spec_version": main.get("spec_version") or "1.0",
        "module_status": main.get("module_status") or {},
        "common_knowledge_baseline": main.get("common_knowledge_baseline") or [],
        "open_decisions": main.get("open_decisions") or [],
        "field_sources": main.get("field_sources") or {},
        "source": main.get("source") or "ai_inferred",
        "change_reason": main.get("change_reason"),
        "created_at": main.get("created_at"),
        "updated_at": main.get("updated_at"),
        "confirmed_at": main.get("confirmed_at"),
        "snapshot_json": main.get("snapshot_json"),
    }
    for module in BIBLE_MODULES:
        rows = await fetch_all(
            session,
            f"SELECT * FROM {_TABLE[module]} WHERE bible_id = :bid ORDER BY {_ORDER_SQL[module]}",
            bid=bible_id,
        )
        payload[module] = _reading_order(
            module, [_row_to_model(module, row) for row in rows]
        )
    return BibleAggregate.model_validate(payload)


async def get_working_bible(session: AsyncSession, project_id: str) -> BibleAggregate | None:
    """当前工作版本：最新且未被 superseded 的那一版。"""
    main = await fetch_one(
        session,
        """
        SELECT * FROM bibles
         WHERE project_id = :pid AND lifecycle_status <> 'superseded'
         ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    return await _aggregate_from_main(session, main) if main else None


async def current_bible(
    session: AsyncSession, project_id: str, *, confirmed_only: bool = False
) -> BibleAggregate | None:
    if confirmed_only:
        main = await fetch_one(
            session,
            """
            SELECT * FROM bibles
             WHERE project_id = :pid AND lifecycle_status = 'confirmed'
             ORDER BY version DESC LIMIT 1
            """,
            pid=project_id,
        )
        return await _aggregate_from_main(session, main) if main else None
    return await get_working_bible(session, project_id)


async def load_document(
    session: AsyncSession,
    project_id: str,
    *,
    confirmed_only: bool = False,
    fallback: bool = True,
) -> dict[str, Any]:
    """**下游统一入口**：拿到旧形状的 Bible 字典。

    闸门、提示词裁剪、Genesis、Contract 编译都走这里。存储换了形状，它们不用动。
    老项目还没迁移时，`fallback=True` 回退到历史存储并即时归一化。
    """
    bible = await current_bible(session, project_id, confirmed_only=confirmed_only)
    if bible is not None:
        return bible.to_legacy_dict()
    if not fallback:
        return {}
    legacy = await _read_legacy_document(session, project_id)
    if not legacy:
        return {}
    from app.services.bible import normalize_bible

    normalized = normalize_bible(legacy)
    return normalized.model_dump(mode="json")


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------
async def create_bible(
    session: AsyncSession,
    project_id: str,
    *,
    source: str = "ai_inferred",
    change_reason: str | None = None,
    user_id: str | None = None,
    status: str = "draft",
    version: int | None = None,
    dependencies: dict[str, int] | None = None,
) -> BibleAggregate:
    """新建一个版本（空实体）。`version` 为空时自动取 `max(version) + 1`。

    生成流程别直接调它：先问 `open_generation_bible`——未确认的草稿该就地覆盖，
    每跑一次就开一版会把版本列表堆成同一份东西的残影。
    """
    async with transaction(session):
        if version is None:
            version = int(
                (
                    await fetch_one(
                        session,
                        "SELECT COALESCE(MAX(version), 0) AS v FROM bibles WHERE project_id = :pid",
                        pid=project_id,
                    )
                    or {}
                ).get("v")
                or 0
            ) + 1
        row = await fetch_one(
            session,
            """
            INSERT INTO bibles
                (project_id, version, lifecycle_status, spec_version, module_status,
                 source, change_reason, created_by, dependencies)
            VALUES
                (:pid, :ver, :status, :spec, CAST(:modules AS jsonb),
                 :source, :reason, :uid, CAST(:deps AS jsonb))
            ON CONFLICT (project_id, version) DO UPDATE
               SET lifecycle_status = EXCLUDED.lifecycle_status,
                   dependencies = EXCLUDED.dependencies,
                   updated_at = now()
            RETURNING *
            """,
            pid=project_id,
            ver=version,
            status=status,
            spec=SPEC_VERSION,
            modules=json_dumps({module: "pending" for module in BIBLE_MODULES}),
            source=source,
            reason=change_reason,
            uid=user_id,
            deps=json_dumps(dependencies or {}),
        )
        # 建了新版本就把工作指针推过去。少这一步，指针会一直停在旧版本上：
        # 前端 `refreshBibleEnvelope()` 读的是指针指向的版本，于是刚扩写好的
        # 字段（外貌 / 硬规则 / 揭示路径）被旧骨架覆盖回页面，看起来「没更新」；
        # 确认动作也会确认到旧版。管线是直接写 `bibles` 的，必须在这里对齐。
        await sync_pointer(session, project_id)
    return await _aggregate_from_main(session, row)


async def _version_referenced(
    session: AsyncSession, project_id: str, version: int
) -> bool:
    """这一版是否被下游文档当成「依据」记了下来。

    Genesis 在 `projects.genesis.upstream.bible_version` 里记着它读的是哪一版，
    `arch_v2.onboarding._genesis_step` 就靠这个数字判断「圣经变了没有」。所以
    被引用的版本号是**内容身份**：内容一换，那份初始状态就指向了另一份骨架，
    而这个数字却看不出来。这样的版本不能就地改写。
    """
    row = await fetch_one(
        session,
        """
        SELECT 1 AS hit
          FROM projects
         WHERE id = CAST(:pid AS UUID)
           AND genesis IS NOT NULL
           -- 先验形状再转 int：genesis 是自由 jsonb，脏数据不该把生成打成 500。
           AND (genesis->'upstream'->>'bible_version') ~ '^[0-9]+$'
           AND (genesis->'upstream'->>'bible_version')::int = :ver
         LIMIT 1
        """,
        pid=project_id,
        ver=version,
    )
    return row is not None


async def _reset_bible_content(
    session: AsyncSession,
    bible_id: str,
    *,
    source: str = "ai_inferred",
    change_reason: str | None = None,
    user_id: str | None = None,
) -> None:
    """把一版草稿清空重写：实体行全删，状态与审计缓存归零。"""
    async with transaction(session):
        for module in BIBLE_MODULES:
            await session.execute(
                text(f"DELETE FROM {_TABLE[module]} WHERE bible_id = :bid"),
                {"bid": bible_id},
            )
        await session.execute(
            text(
                """
                UPDATE bibles
                   SET lifecycle_status = 'draft',
                       module_status = CAST(:modules AS jsonb),
                       common_knowledge_baseline = '[]'::jsonb,
                       open_decisions = '[]'::jsonb,
                       field_sources = '{}'::jsonb,
                       dependencies = '{}'::jsonb,
                       outdated_reason = NULL,
                       audit_cache = NULL,
                       snapshot_json = NULL,
                       confirmed_at = NULL,
                       source = :source,
                       change_reason = :reason,
                       created_by = COALESCE(CAST(:uid AS uuid), created_by),
                       updated_at = now()
                 WHERE id = :bid
                """
            ),
            {
                "bid": bible_id,
                "modules": json_dumps({module: "pending" for module in BIBLE_MODULES}),
                "source": source,
                "reason": change_reason,
                "uid": user_id,
            },
        )


async def open_generation_bible(
    session: AsyncSession,
    project_id: str,
    *,
    source: str = "ai_inferred",
    change_reason: str | None = None,
    user_id: str | None = None,
    rewrite_dependents: bool = False,
) -> tuple[BibleAggregate, bool]:
    """生成前拿到「这次要写的那一版」：草稿就地覆盖，确认过的才另起一版。

    版本号是给**确认过的历史**用的。没确认的工作版本来就不算历史：再为它开一版，
    只会让版本列表堆满同一份东西的残影（实测一个项目重跑开局包几次就是 12 版，
    作者分不清哪版是准的）。所以：

    - 当前工作版**未确认** → 就地清空重写，版本号不变；
    - 当前工作版**已确认** → `create_bible` 开新版本，旧版留作基线。

    一个例外：这一版被 Genesis 记着（`rewrite_dependents=False` 时）也不能就地
    改写。版本号是那份初始状态的「内容身份」，就地换内容会让它静默指向另一份
    骨架，而 `_genesis_step` 比数字只会得出「没变」。这种情况照旧开新版本。
    开局包会连 Genesis 一起重写，所以它传 `rewrite_dependents=True`。

    返回 `(aggregate, reused)`：`reused=True` 表示这一版是被就地重写的旧草稿。
    """
    working = await get_working_bible(session, project_id)
    if working is not None and working.lifecycle_status != "confirmed":
        if rewrite_dependents or not await _version_referenced(
            session, project_id, working.version
        ):
            await _reset_bible_content(
                session,
                working.id,
                source=source,
                change_reason=change_reason,
                user_id=user_id,
            )
            # 就地覆盖没有新建版本，指针停在原处；但它的 `confirmed_version`
            # 可能还没对齐（例如刚被 discard 过），顺手同步一次。
            await sync_pointer(session, project_id)
            refreshed = await get_bible_by_id(session, working.id)
            return (refreshed or working), True
    return (
        await create_bible(
            session,
            project_id,
            source=source,
            change_reason=change_reason,
            user_id=user_id,
        ),
        False,
    )


async def copy_to_draft(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    change_reason: str | None = None,
) -> BibleAggregate:
    """把当前工作版复制成一份新草稿（扩写前用）。

    扩写只能改草稿：确认版是契约 `source_refs` 与 Genesis 依赖边的落点，就地
    扩写等于让历史约束失去依据。以前 `expand_bible` 只会抛一句「请先复制一版
    草稿」，而界面上根本没有这个动作——作者要么整份重生成（把已确认的内容全
    丢掉），要么卡死。

    `field_sources` 一并复制：扩写靠它判断哪些字段是作者改过的（`user_edited`
    的字段只能补空，不能回滚），丢了它就等于允许扩写覆盖作者的判断。
    """
    source = await get_working_bible(session, project_id)
    if source is None:
        raise ValueError("没有可复制的 Bible 版本")

    draft = await create_bible(
        session,
        project_id,
        change_reason=change_reason or f"从 v{source.version} 复制草稿（扩写前）",
        user_id=user_id,
        dependencies={"bible": source.version},
    )
    for module in BIBLE_MODULES:
        entities = source.module(module)
        # 状态跟着内容走：骨架期模块复制过来仍是 blueprint，不能一律记成
        # expanded——那会让界面以为扩写已经跑完，补全入口再也不出现。
        await replace_module(
            session,
            draft.id,
            module,
            entities,
            status=source.module_status.get(
                module, "expanded" if entities else "pending"
            ),
        )
    await set_table_fields(
        session,
        draft.id,
        common_knowledge_baseline=list(source.common_knowledge_baseline or []),
        open_decisions=[d.model_dump(mode="json") for d in source.open_decisions],
    )
    await set_field_sources(session, draft.id, dict(source.field_sources or {}))
    await sync_field_sources(session, draft.id, dict(source.field_sources or {}))
    return await get_bible_by_id(session, draft.id) or draft


async def replace_module(
    session: AsyncSession,
    bible_id: str,
    module: str,
    entities: Sequence[Any],
    *,
    status: str = "expanded",
) -> None:
    """整模块替换（Phase 1 骨架写入、整模块重生成都走这里）。"""
    if module not in _TABLE:
        raise KeyError(f"未知 Bible 模块：{module}")
    table = _TABLE[module]
    id_field = MODULE_ID_FIELD[module]
    async with transaction(session):
        await session.execute(
            text(f"DELETE FROM {table} WHERE bible_id = :bid"), {"bid": bible_id}
        )
        for entity in entities:
            if module == "characters" and isinstance(entity, BibleCharacter):
                entity.narrative_anchor = _derive_anchor(entity)  # type: ignore[assignment]
            values = _row_values(module, entity)
            values = _clip_texts(values, await _text_limits(session, module))
            columns = [id_field, *[c for c in _columns(module) if c != id_field]]
            columns = [c for c in columns if c in values]
            placeholders = []
            params: dict[str, Any] = {"bid": bible_id}
            for column in columns:
                if _is_json_column(module, column):
                    placeholders.append(f"CAST(:{column} AS jsonb)")
                else:
                    placeholders.append(f":{column}")
                params[column] = values.get(column)
            await session.execute(
                text(
                    f"INSERT INTO {table} (bible_id, {', '.join(columns)}) "
                    f"VALUES (:bid, {', '.join(placeholders)})"
                ),
                params,
            )
        await session.execute(
            text(
                "UPDATE bibles SET module_status = module_status || CAST(:patch AS jsonb), "
                "updated_at = now() WHERE id = :bid"
            ),
            {"bid": bible_id, "patch": json_dumps({module: status})},
        )


async def upsert_entities(
    session: AsyncSession,
    bible_id: str,
    module: str,
    entities: Iterable[dict[str, Any] | Any],
    *,
    status: str = "expanded",
) -> int:
    """增量写入（Phase 2 扩写）。

    只写模型给出的字段；`field_sources` 里标了 `user_edited` / `user_input`
    的字段**一律跳过**——扩写只能补空，不能回滚作者的判断。
    """
    if module not in _TABLE:
        raise KeyError(f"未知 Bible 模块：{module}")
    table = _TABLE[module]
    id_field = MODULE_ID_FIELD[module]
    model_cls = MODULE_MODELS[module]

    written = 0
    async with transaction(session):
        for raw in entities:
            entity = raw if isinstance(raw, BaseModel) else model_cls.model_validate(raw)
            entity_id = getattr(entity, id_field, None)
            if not entity_id:
                continue
            existing = await fetch_one(
                session,
                f"SELECT * FROM {table} WHERE bible_id = :bid AND {id_field} = :eid",
                bid=bible_id,
                eid=entity_id,
            )
            if existing is None:
                # 扩写不能凭空造实体：骨架里没有的 ID 直接忽略，避免悬空引用。
                logger.info("bible_store: 扩写出现骨架外实体，已忽略 %s/%s", module, entity_id)
                continue
            sources = existing.get("field_sources") or {}
            patch = entity.model_dump(mode="json", exclude={"field_sources"}, exclude_unset=True)
            protected = {
                field for field, source in sources.items()
                if source in ("user_input", "user_edited", "confirmed")
            }
            values = {
                key: value
                for key, value in patch.items()
                if key not in protected and key != id_field and key in _columns(module)
            }
            values = _clip_texts(values, await _text_limits(session, module))
            if not values:
                continue
            assignments = []
            params: dict[str, Any] = {"bid": bible_id, "eid": entity_id}
            for column, value in values.items():
                if _is_json_column(module, column):
                    # JSON 列里的**子对象**要合并，不能整块覆盖。
                    #
                    # `voice_profile` 就是典型：补 `speech_style` 时如果整块写成
                    # `{"speech_style": ...}`，上一次补的 `catchphrase` 就没了。
                    # 演出卡于是永远补不齐——补口吻抹掉口头禅、补口头禅抹掉口吻，
                    # 每次点「补齐演出卡」都只填一个字段，缺口提示永远挂着。
                    current = existing.get(column)
                    if isinstance(value, dict) and isinstance(current, dict):
                        value = {**current, **value}
                    assignments.append(f"{column} = CAST(:{column} AS jsonb)")
                    params[column] = None if value is None else json_dumps(value)
                else:
                    assignments.append(f"{column} = :{column}")
                    params[column] = value
            await session.execute(
                text(
                    f"UPDATE {table} SET {', '.join(assignments)}, updated_at = now() "
                    f"WHERE bible_id = :bid AND {id_field} = :eid"
                ),
                params,
            )
            written += 1
        await session.execute(
            text(
                "UPDATE bibles SET module_status = module_status || CAST(:patch AS jsonb), "
                "updated_at = now() WHERE id = :bid"
            ),
            {"bid": bible_id, "patch": json_dumps({module: status})},
        )
    return written


async def insert_entities(
    session: AsyncSession,
    bible_id: str,
    module: str,
    entities: Iterable[dict[str, Any] | Any],
    *,
    status: str = "expanded",
) -> int:
    """新增实体（扩写期的 `new_*` 区块）。

    与 `upsert_entities` 的分工：那个只补已有行的字段，这个只插新行。骨架是按
    t=0 截取的，后续剧情必须的人物/场景/势力根本不在骨架里，没有插入路径，
    Bible 就永远长不出第二个角色。已存在的 ID 一律跳过——作者编辑过的行不能
    被同一次生成悄悄覆盖。
    """
    if module not in _TABLE:
        raise KeyError(f"未知 Bible 模块：{module}")
    table = _TABLE[module]
    id_field = MODULE_ID_FIELD[module]
    model_cls = MODULE_MODELS[module]

    written = 0
    async with transaction(session):
        for raw in entities:
            entity = raw if isinstance(raw, BaseModel) else model_cls.model_validate(raw)
            entity_id = getattr(entity, id_field, None)
            if not entity_id:
                continue
            existing = await fetch_one(
                session,
                f"SELECT {id_field} FROM {table} WHERE bible_id = :bid AND {id_field} = :eid",
                bid=bible_id,
                eid=entity_id,
            )
            if existing is not None:
                continue
            if module == "characters" and isinstance(entity, BibleCharacter):
                entity.narrative_anchor = _derive_anchor(entity)  # type: ignore[assignment]
            values = _row_values(module, entity)
            values = _clip_texts(values, await _text_limits(session, module))
            columns = [id_field, *[c for c in _columns(module) if c != id_field]]
            columns = [c for c in columns if c in values]
            placeholders = []
            params: dict[str, Any] = {"bid": bible_id}
            for column in columns:
                if _is_json_column(module, column):
                    placeholders.append(f"CAST(:{column} AS jsonb)")
                else:
                    placeholders.append(f":{column}")
                params[column] = values.get(column)
            await session.execute(
                text(
                    f"INSERT INTO {table} (bible_id, {', '.join(columns)}) "
                    f"VALUES (:bid, {', '.join(placeholders)})"
                ),
                params,
            )
            written += 1
        if written:
            await session.execute(
                text(
                    "UPDATE bibles SET module_status = module_status || CAST(:patch AS jsonb), "
                    "updated_at = now() WHERE id = :bid"
                ),
                {"bid": bible_id, "patch": json_dumps({module: status})},
            )
    return written


async def set_module_status(
    session: AsyncSession, bible_id: str, statuses: dict[str, str]
) -> None:
    await session.execute(
        text(
            "UPDATE bibles SET module_status = module_status || CAST(:patch AS jsonb), "
            "updated_at = now() WHERE id = :bid"
        ),
        {"bid": bible_id, "patch": json_dumps(statuses)},
    )


async def set_table_fields(
    session: AsyncSession,
    bible_id: str,
    *,
    common_knowledge_baseline: list[str] | None = None,
    open_decisions: list[dict[str, Any]] | None = None,
) -> None:
    patches: dict[str, str] = {}
    params: dict[str, Any] = {"bid": bible_id}
    if common_knowledge_baseline is not None:
        patches["common_knowledge_baseline"] = "CAST(:ckb AS jsonb)"
        params["ckb"] = json_dumps(list(common_knowledge_baseline))
    if open_decisions is not None:
        patches["open_decisions"] = "CAST(:od AS jsonb)"
        params["od"] = json_dumps(list(open_decisions))
    if not patches:
        return
    assignments = ", ".join(f"{key} = {expr}" for key, expr in patches.items())
    await session.execute(
        text(f"UPDATE bibles SET {assignments}, updated_at = now() WHERE id = :bid"),
        params,
    )


async def set_field_sources(
    session: AsyncSession, bible_id: str, patch: dict[str, str]
) -> None:
    """记录字段来源（`characters.char_02.baseline_goal` -> `user_edited`）。"""
    if not patch:
        return
    await session.execute(
        text(
            "UPDATE bibles SET field_sources = field_sources || CAST(:patch AS jsonb), "
            "updated_at = now() WHERE id = :bid"
        ),
        {"bid": bible_id, "patch": json_dumps(patch)},
    )


#: 旧形状数组键 -> 模块。
_PATH_MODULES = {
    "characters": "characters",
    "key_items": "items",
    "mystery_registry": "mysteries",
    "locations": "locations",
    "factions": "factions",
    "power_systems": "power_systems",
    "relationships": "relationships",
}


def _parse_source_path(path: str) -> tuple[str, int | str | None, str] | None:
    """`characters.3.baseline_goal` / `characters[3].baseline_goal` -> (module, 3, field)。"""
    import re as _re

    raw = path.strip()
    if not raw:
        return None
    parts: list[str] = []
    for chunk in _re.split(r"\.", raw):
        match = _re.match(r"^([^\[]*)(?:\[(\d+)\])?$", chunk)
        if not match:
            parts.append(chunk)
            continue
        head, idx = match.group(1), match.group(2)
        if head:
            parts.append(head)
        if idx is not None:
            parts.append(idx)
    if len(parts) < 2:
        return None
    head, selector = parts[0], parts[1]
    field = ".".join(parts[2:]) if len(parts) > 2 else ""
    if head == "world":
        if selector.isdigit():
            return ("rules", int(selector), field)
        return ("worlds", 0, selector)
    module = _PATH_MODULES.get(head)
    if not module:
        return None
    return (module, int(selector) if str(selector).isdigit() else selector, field)


async def sync_field_sources(
    session: AsyncSession, bible_id: str, sources: dict[str, str]
) -> None:
    """把整文档路径形式的 field_sources 下沉到实体行。

    扩写（`upsert_entities`）读的是实体行上的来源标记；不同步这一层，作者改过的
    字段会在下一次扩写时被模型覆盖回去。
    """
    if not sources:
        return
    aggregate = await get_bible_by_id(session, bible_id)
    if aggregate is None:
        return
    pending: dict[tuple[str, str, str], str] = {}
    for path, source in sources.items():
        parsed = _parse_source_path(path)
        if not parsed:
            continue
        module, selector, field_name = parsed
        entities = aggregate.module(module)
        if not entities:
            continue
        if isinstance(selector, int):
            if not (0 <= selector < len(entities)):
                continue
            entity = entities[selector]
        else:
            entity = next(
                (e for e in entities if getattr(e, MODULE_ID_FIELD[module], None) == selector),
                None,
            )
        if entity is None or not field_name:
            continue
        entity_id = str(getattr(entity, MODULE_ID_FIELD[module]))
        pending[(module, entity_id, field_name)] = source
    if not pending:
        return
    grouped: dict[tuple[str, str], dict[str, str]] = {}
    for (module, entity_id, field_name), source in pending.items():
        grouped.setdefault((module, entity_id), {})[field_name] = source
    async with transaction(session):
        for (module, entity_id), patch in grouped.items():
            await session.execute(
                text(
                    f"UPDATE {_TABLE[module]} "
                    f"SET field_sources = field_sources || CAST(:patch AS jsonb) "
                    f"WHERE bible_id = :bid AND {MODULE_ID_FIELD[module]} = :eid"
                ),
                {"bid": bible_id, "eid": entity_id, "patch": json_dumps(patch)},
            )


# ---------------------------------------------------------------------------
# 确认 / 放弃草稿
# ---------------------------------------------------------------------------
def snapshot_of(bible: BibleAggregate) -> dict[str, Any]:
    """确认时冻结的快照：旧形状 + 元数据。

    下游只读快照，因此契约里的 `bible.characters.xxx` 引用在任何时候都能复现。
    """
    payload = bible.to_legacy_dict()
    payload["_meta"] = {
        "bible_id": bible.id,
        "version": bible.version,
        "spec_version": bible.spec_version,
        "module_status": bible.module_status,
        "open_decisions": [d.model_dump(mode="json") for d in bible.open_decisions],
        "snapshot_schema": "3.0",
    }
    return payload


async def confirm_bible(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """确认工作版本；旧确认版转 superseded，并把全量快照冻结。"""
    working = await get_working_bible(session, project_id)
    if working is None:
        raise NotFound("Bible 尚未生成，无法确认", details={"project_id": project_id})
    if expected_version is not None and working.version != expected_version:
        raise Conflict("版本号已过时，请刷新后重试确认")

    snapshot = snapshot_of(working)
    async with transaction(session):
        await session.execute(
            text(
                "UPDATE bibles SET lifecycle_status = 'superseded', updated_at = now() "
                "WHERE project_id = :pid AND lifecycle_status = 'confirmed'"
            ),
            {"pid": project_id},
        )
        # 确认即接受这份审计结论：与 `document_envelope.confirm_document` 一致地
        # 清掉缓存，否则已确认版本在界面上仍挂着「建议微调」的警告。
        await session.execute(
            text(
                """
                UPDATE bibles
                   SET lifecycle_status = 'confirmed',
                       snapshot_json = CAST(:snap AS jsonb),
                       audit_cache = NULL,
                       confirmed_at = now(),
                       updated_at = now()
                 WHERE id = :bid
                """
            ),
            {"bid": working.id, "snap": json_dumps(snapshot)},
        )
        await session.execute(
            text(
                "UPDATE projects SET bible_version = :ver, updated_at = now() WHERE id = :pid"
            ),
            {"pid": project_id, "ver": working.version},
        )
    return {"id": working.id, "version": working.version, "status": "confirmed", "document": snapshot}


async def discard_draft(
    session: AsyncSession, project_id: str
) -> BibleAggregate:
    """丢弃未确认的工作版本，回退到最近一次确认版。"""
    confirmed = await current_bible(session, project_id, confirmed_only=True)
    if confirmed is None:
        raise Conflict("当前没有可放弃的草稿版本")
    working = await get_working_bible(session, project_id)
    if working is None or working.version <= confirmed.version:
        raise Conflict("当前没有可放弃的草稿版本")
    async with transaction(session):
        if working.version != confirmed.version:
            await session.execute(
                text("DELETE FROM bibles WHERE id = :bid"), {"bid": working.id}
            )
        await session.execute(
            text("UPDATE projects SET bible_version = :ver WHERE id = :pid"),
            {"pid": project_id, "ver": confirmed.version},
        )
    return confirmed


# ---------------------------------------------------------------------------
# 旧数据迁移
# ---------------------------------------------------------------------------
async def _table_exists(session: AsyncSession, name: str) -> bool:
    row = await fetch_one(session, "SELECT to_regclass(:name) AS reg", name=f"public.{name}")
    return bool(row and row.get("reg"))


async def _read_legacy_document(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """按「越新越优先」的顺序，从旧存储里读出一份完整 Bible 文档。

    0037 只新增结构、不删旧表（见 `bible_v3_0037.sql` §6），所以这里三条回退
    链都还活着：

    1. `story_bibles`（0027 起的一级文档，字段最全）；
    2. `world_bible_versions`（0012 起的版本快照）；
    3. `project_document_versions[doc_type='bible']`（0032 起的信封草稿）。

    `world_bibles` 不在这条链上：它只有 `rules / power_system / geography /
    factions` 四块碎片，没有人物与谜题，读出来也拼不成一份 Bible；它的规则
    已经由本迁移的 §4 搬进 `contract_clauses`。

    确认版优先于草稿：迁移的目标是「保住作者已经认过的那一份」。
    """
    if await _table_exists(session, "story_bibles"):
        row = await fetch_one(
            session,
            """
            SELECT document FROM story_bibles
             WHERE project_id = :pid
             ORDER BY (status = 'confirmed') DESC, version DESC
             LIMIT 1
            """,
            pid=project_id,
        )
        if row and isinstance(row.get("document"), dict) and row["document"]:
            return dict(row["document"])

    if await _table_exists(session, "world_bible_versions"):
        row = await fetch_one(
            session,
            "SELECT snapshot FROM world_bible_versions WHERE project_id = :pid "
            "ORDER BY version DESC LIMIT 1",
            pid=project_id,
        )
        if row and isinstance(row.get("snapshot"), dict) and row["snapshot"]:
            return dict(row["snapshot"])

    if await _table_exists(session, "project_document_versions"):
        row = await fetch_one(
            session,
            """
            SELECT data FROM project_document_versions
             WHERE project_id = :pid AND doc_type = 'bible'
             ORDER BY (lifecycle_status = 'confirmed') DESC, version DESC
             LIMIT 1
            """,
            pid=project_id,
        )
        if row and isinstance(row.get("data"), dict) and row["data"]:
            return dict(row["data"])

    return {}


def _split_text_list(value: Any) -> list[str]:
    """把「数组」或「；拼起来的一句字符串」统一成 `list[str]`。

    旧形状里 `rules.absolute_limits` 是一句话（三条约束用「；」连着），v3 正本是
    `limitations: list[str]`。原样 `[str(value)]` 收下的话，三条约束会塌成一条，
    作者在界面上改一个字，整段就被合并成一句长文。
    """
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [part.strip() for part in value.split("；") if part.strip()]
    return []


def _stage(item: dict[str, Any]) -> str:
    """旧形状里的生命周期阶段；缺省 active（旧数据与既有写入都没写过这个键）。"""
    value = str(item.get("stage") or "active").strip().lower()
    return "inactive" if value == "inactive" else "active"


def from_legacy_document(document: dict[str, Any]) -> dict[str, list[Any]]:
    """把旧 `NovelBibleV2` 形状拆成 9 组 v3 实体。

    这是迁移映射表：字段名不完全同名的，一律在这里显式对齐，不在运行时猜。
    """
    from app.services.bible import normalize_bible

    bible = normalize_bible(document)
    data = bible.model_dump(mode="json")

    world_raw = data.get("world") or {}
    # `background` / `setting` 是两件事，不能再用 `or` 互相顶替。只有在老数据
    # 确实只写了一段时，才让另一段跟着它（`normalize_bible` 已做这层兼容）。
    background = (world_raw.get("background") or "").strip()
    setting = (world_raw.get("setting") or "").strip()
    summary = str(world_raw.get("summary") or "").strip() or None
    # 老形状的 `era` 就是一句人话（"现代" / "近未来"），v3 才是
    # `{name, description}`。不是 dict 就当时代名收下——否则作者写的时代
    # 会在拆表时静默消失。
    era_field = world_raw.get("era")
    if isinstance(era_field, dict):
        era_raw = era_field
    elif isinstance(era_field, str) and era_field.strip():
        era_raw = {"name": era_field.strip()}
    else:
        era_raw = {}
    env_raw = (
        world_raw.get("environment")
        if isinstance(world_raw.get("environment"), dict) else {}
    )
    civ_raw = (
        world_raw.get("civilization")
        if isinstance(world_raw.get("civilization"), dict) else {}
    )
    space_raw = (
        world_raw.get("spatial_structure")
        if isinstance(world_raw.get("spatial_structure"), dict) else {}
    )
    worlds = [
        BibleWorld(
            stage=_stage(world_raw),
            world_id=str(world_raw.get("world_id") or "world_01"),
            name=str(world_raw.get("name") or "主世界"),
            world_type=str(world_raw.get("world_type") or "other"),
            core_premise=str(
                world_raw.get("core_premise") or (background[:200] if background else "（未填）")
            ),
            background=background,
            setting=setting,
            era=EraInfo(
                name=str(era_raw.get("name") or ""),
                description=str(era_raw.get("description") or world_raw.get("era_and_tech_level") or ""),
            ),
            environment=EnvironmentInfo(
                # 正本是 `environment = {description, key_features}`；
                # `macro_environment` 只是它的一句旧摘要，只在没有正本时兜底。
                description=str(
                    env_raw.get("description") or world_raw.get("macro_environment") or ""
                ),
                key_features=[str(x) for x in (env_raw.get("key_features") or [])],
            ),
            civilization=CivilizationInfo(
                development_level=str(civ_raw.get("development_level") or ""),
                social_structure=str(civ_raw.get("social_structure") or ""),
                institutions=[str(x) for x in (civ_raw.get("institutions") or [])],
            ),
            spatial_structure=SpatialStructure(
                description=str(space_raw.get("description") or ""),
                regions=[str(x) for x in (space_raw.get("regions") or [])],
            ),
            summary=summary,
        )
    ]

    rules = [
        BibleRule(
            stage=_stage(item),
            rule_id=str(item.get("rule_id") or f"rule_{idx:02d}"),
            name=str(item.get("name") or f"世界规则_{idx}"),
            statement=str(item.get("description") or ""),
            scope=str(item.get("scope") or "universal"),
            limitations=_split_text_list(item.get("absolute_limits")),
            domain=str(item.get("domain") or "other"),
            conditions=list(item.get("conditions") or []),
            effects=list(item.get("effects") or []),
            exceptions=list(item.get("exceptions") or []),
            related_rule_ids=list(item.get("related_rule_ids") or []),
        )
        for idx, item in enumerate(world_raw.get("world_rules") or [], start=1)
    ]

    power_systems = [
        BiblePowerSystem(
            stage=_stage(item),
            system_id=str(item.get("system_id") or f"sys_{idx:02d}"),
            name=str(item.get("name") or f"力量体系_{idx}"),
            category=str(item.get("category") or "other"),
            core_mechanic=str(item.get("core_mechanic") or ""),
            benefits_or_uses=list(item.get("benefits_or_uses") or []),
            limitations_and_costs=list(item.get("limitations_and_costs") or []),
            power_source=item.get("activation_and_rules"),
            progression_description=item.get("progression_description"),
            tier_system=[
                PowerTierV3(
                    tier_level=t.get("tier_level"),
                    tier_name=t.get("tier_name") or "",
                    requirements=[str(x) for x in (t.get("requirements") or []) if str(x).strip()],
                    capabilities=(
                        [str(x) for x in (t.get("capabilities") or []) if str(x).strip()]
                        or ([str(t["description"])] if t.get("description") else [])
                    ),
                    cost_or_limits=t.get("cost_or_limits") or "",
                )
                for t in (item.get("tier_system") or [])
            ],
            hard_rules=list(item.get("hard_rules") or []),
            related_rule_ids=list(item.get("related_rule_ids") or []),
        )
        for idx, item in enumerate(data.get("power_systems") or [], start=1)
    ]

    characters = [
        BibleCharacter(
            stage=_stage(item),
            character_id=str(item.get("character_id") or f"char_{idx:02d}"),
            name=str(item.get("name") or ""),
            role_tier=str(item.get("role_tier") or "supporting"),
            # 缺性别就是「没写」，不是「其他」——补一个具体取值会让闸门
            # 误以为作者已经指定过（inactive 后备角色允许缺性别；active 由闸门拦）。
            gender=str(item.get("gender") or ""),
            age=str(item.get("age") or ""),
            public_identity=str(item.get("public_identity") or ""),
            core_contrast=str(
                item.get("core_contrast") or str(item.get("personality") or "")[:200]
            ),
            baseline_goal=str(item.get("baseline_goal") or ""),
            narrative_value=str(item.get("narrative_value") or ""),
            appearance=item.get("appearance"),
            personality=item.get("personality"),
            background=(
                CharacterBackground.model_validate(item["background"])
                if isinstance(item.get("background"), dict) else CharacterBackground()
            ),
            stable_traits=list(item.get("stable_traits") or []),
            initial_abilities_or_skills=list(item.get("initial_abilities_or_skills") or []),
            voice_profile=(
                VoiceProfileV3.model_validate(item["voice_profile"])
                if isinstance(item.get("voice_profile"), dict)
                else (
                    # 老形状只有一句 `speech_style`，v3 才有完整的声线档案。
                    # 不兜这一步，作者写的说话方式会在拆表时整段消失。
                    VoiceProfileV3(speech_style=str(item["speech_style"]))
                    if str(item.get("speech_style") or "").strip()
                    else None
                )
            ),
        )
        for idx, item in enumerate(data.get("characters") or [], start=1)
    ]

    relationships = [
        BibleRelationship(
            stage=_stage(item),
            relationship_id=str(item.get("relationship_id") or f"rel_{idx:02d}"),
            party_a_id=str(item.get("party_a_id") or ""),
            party_b_id=str(item.get("party_b_id") or ""),
            relation_label=str(item.get("relation_label") or "盟友"),
            emotional_foundation=item.get("emotional_foundation"),
            interaction_chemistry=item.get("interaction_chemistry"),
        )
        for idx, item in enumerate(data.get("relationships") or [], start=1)
        if item.get("party_a_id") and item.get("party_b_id")
    ]

    factions = [
        BibleFaction(
            stage=_stage(item),
            faction_id=str(item.get("faction_id") or f"fac_{idx:02d}"),
            name=str(item.get("name") or ""),
            # 老形状的 `nature` 是一句人话（"由回廊之主驱动…"），不是势力类型；
            # 早先把它塞进 `faction_type`，类型列被写成人话、投影回来又变成
            # 枚举兜底值，作者写的性质就没了。它属于 `doctrine`。
            faction_type=str(item.get("faction_type") or "组织"),
            purpose=str(
                item.get("purpose") or item.get("doctrine") or item.get("nature") or ""
            ),
            narrative_value=str(
                item.get("narrative_value") or item.get("influence_scope") or ""
            ),
            base_location_id=item.get("base_location_id"),
            doctrine=str(item.get("doctrine") or item.get("nature") or "") or None,
            social_status=item.get("social_status"),
            structure=(
                StructureInfo.model_validate(item["structure"])
                if isinstance(item.get("structure"), dict) else StructureInfo()
            ),
            methods=list(item.get("methods") or []),
            limitations=list(item.get("limitations") or []),
        )
        for idx, item in enumerate(data.get("factions") or [], start=1)
    ]

    locations = [
        BibleLocation(
            stage=_stage(item),
            location_id=str(item.get("location_id") or f"loc_{idx:02d}"),
            name=str(item.get("name") or ""),
            location_type=str(item.get("location_type") or "场景"),
            strategic_value=str(item.get("strategic_value") or ""),
            terrain_and_climate=item.get("terrain_and_climate"),
            sensory_detail=item.get("sensory_detail"),
            stable_features=list(item.get("stable_features") or []),
            access_conditions=list(item.get("access_conditions") or []),
            connected_location_ids=list(item.get("connected_location_ids") or []),
            related_rule_ids=list(item.get("related_rule_ids") or []),
        )
        for idx, item in enumerate(data.get("locations") or [], start=1)
    ]

    items = [
        BibleItem(
            stage=_stage(item),
            item_id=str(item.get("item_id") or f"item_{idx:02d}"),
            name=str(item.get("name") or ""),
            item_type=str(item.get("item_type") or "artifact"),
            inherent_properties=str(item.get("inherent_properties") or ""),
            narrative_value=str(item.get("narrative_value") or ""),
            physical_appearance=item.get("physical_appearance"),
            abnormal_detail=item.get("abnormal_detail"),
            origin=item.get("origin") or item.get("origin_lore"),
            usage_conditions=list(item.get("usage_conditions") or []),
            limitations=list(item.get("limitations") or []),
            related_rule_ids=list(item.get("related_rule_ids") or []),
        )
        for idx, item in enumerate(data.get("key_items") or [], start=1)
    ]

    mysteries = [
        BibleMystery(
            stage=_stage(item),
            mystery_id=str(item.get("mystery_id") or f"mys_{idx:02d}"),
            title=str(item.get("title") or ""),
            question=str(item.get("question") or ""),
            truth_summary=item.get("truth_summary"),
            reveal_stage=str(item.get("reveal_stage") or "mid"),
            decision_deadline_chapter=item.get("decision_deadline_chapter"),
            reveal_plan=list(item.get("reveal_plan") or []),
            must_hide_until_reveal=list(item.get("must_hide_until_reveal") or []),
        )
        for idx, item in enumerate(data.get("mystery_registry") or [], start=1)
    ]

    return {
        "worlds": worlds,
        "rules": rules,
        "power_systems": power_systems,
        "characters": characters,
        "relationships": relationships,
        "factions": factions,
        "locations": locations,
        "items": items,
        "mysteries": mysteries,
        "_common_knowledge_baseline": list(data.get("common_knowledge_baseline") or []),
        "_open_decisions": [
            OpenDecision(
                decision_id=str(item.get("decision_id") or f"dec_{idx:02d}"),
                question=str(item.get("item") or item.get("field") or ""),
                reason=str(item.get("reason") or ""),
                impact=str(item.get("impact") or ""),
                importance=str(item.get("importance") or "medium"),
                related_entity_ids=[
                    str(x) for x in (item.get("related_entity_ids") or [])
                ],
            ).model_dump(mode="json")
            for idx, item in enumerate(data.get("unresolved_items") or [], start=1)
        ],
    }


async def write_legacy_document(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any],
    *,
    source: str = "migrated",
    change_reason: str | None = None,
    user_id: str | None = None,
) -> BibleAggregate:
    """把一份旧形状 Bible 落成一套完整实体（迁移与「整份覆盖写入」共用）。

    整份写入必须是一个事务：`create_bible` 建主行、九个模块逐张表落、最后补
    表级字段。中途失败留下的是「有主行、少两个模块」的半截 Bible——比没有
    Bible 更难查。包在 `transaction()` 里之后，内层 `create_bible` /
    `replace_module` 会并进来而不是各自提交（外层事务 origin=BEGIN）。
    """
    groups = from_legacy_document(document)
    async with transaction(session):
        bible = await create_bible(
            session,
            project_id,
            source=source,
            change_reason=change_reason,
            user_id=user_id,
        )
        for module in BIBLE_MODULES:
            # 状态跟着内容走（与 `save_envelope(replace=True)` 同口径）：最小骨架
            # 经确认路径整体写入时记 blueprint，无条件 expanded 会谎报扩写已跑完。
            await replace_module(
                session,
                bible.id,
                module,
                groups[module],
                status=module_status_of(module, groups[module]),
            )
        await set_table_fields(
            session,
            bible.id,
            common_knowledge_baseline=groups["_common_knowledge_baseline"],
            open_decisions=groups["_open_decisions"],
        )
    return await get_bible(session, project_id, bible.version) or bible


async def migrate_legacy_bibles(
    session: AsyncSession,
    *,
    limit: int | None = None,
    confirm: bool = True,
) -> dict[str, int]:
    """把还没有 `bibles` 行的老项目迁到 v3。

    幂等：已经有任何 `bibles` 行的项目直接跳过。

    `confirm=True` 时把迁移结果直接确认。老项目的 Bible 本来就是「作者已经在
    建书时确认过」的那一份，迁过来却停在 draft，会让「当前 Bible」读不到内容
    （确认版优先），等于迁移后界面全空。
    """
    sql = """
        SELECT p.id
          FROM projects p
         WHERE NOT EXISTS (SELECT 1 FROM bibles b WHERE b.project_id = p.id)
           AND p.archived_at IS NULL
         ORDER BY p.created_at
    """
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = await fetch_all(session, sql)
    migrated = 0
    skipped = 0
    for row in rows:
        project_id = str(row["id"])
        document = await _read_legacy_document(session, project_id)
        if not document:
            skipped += 1
            continue
        await write_legacy_document(
            session,
            project_id,
            document,
            source="migrated_v3",
            change_reason="0037 迁移：旧 Bible 收敛为实体表",
        )
        if confirm:
            await confirm_bible(session, project_id)
        migrated += 1
    logger.info("bible_store: 迁移完成 migrated=%s skipped=%s", migrated, skipped)
    return {"migrated": migrated, "skipped": skipped}


# ---------------------------------------------------------------------------
# 旧形状 -> 实体：字段级补丁（编辑保存走这里）
# ---------------------------------------------------------------------------
#: 旧 `NovelBibleV2` 字段名 -> v3 字段名。只映射「旧形状里存在」的字段；
#: v3 独有字段（sensory_detail / narrative_value / core_contrast …）不在这里，
#: 因此编辑保存永远不会把它们抹掉。
_LEGACY_FIELD_MAP: dict[str, dict[str, str]] = {
    "worlds": {
        "name": "name",
        "stage": "stage",
        "world_type": "world_type",
        "core_premise": "core_premise",
        "background": "background",
        "setting": "setting",
        "summary": "summary",
        "era": "era",
        "environment": "environment",
        "civilization": "civilization",
        "spatial_structure": "spatial_structure",
    },
    "rules": {
        "rule_id": "rule_id",
        "name": "name",
        "stage": "stage",
        "description": "statement",
        "scope": "scope",
        "absolute_limits": "limitations",
        "domain": "domain",
        "conditions": "conditions",
        "effects": "effects",
        "exceptions": "exceptions",
        "related_rule_ids": "related_rule_ids",
    },
    "power_systems": {
        "system_id": "system_id",
        "name": "name",
        "stage": "stage",
        "category": "category",
        "core_mechanic": "core_mechanic",
        "benefits_or_uses": "benefits_or_uses",
        "limitations_and_costs": "limitations_and_costs",
        "hard_rules": "hard_rules",
        "tier_system": "tier_system",
        "activation_and_rules": "power_source",
        "progression_description": "progression_description",
        "related_rule_ids": "related_rule_ids",
    },
    "characters": {
        "character_id": "character_id",
        "name": "name",
        "stage": "stage",
        "role_tier": "role_tier",
        "gender": "gender",
        "age": "age",
        "public_identity": "public_identity",
        "appearance": "appearance",
        "personality": "personality",
        "stable_traits": "stable_traits",
        "initial_abilities_or_skills": "initial_abilities_or_skills",
        "baseline_goal": "baseline_goal",
        "core_contrast": "core_contrast",
        "narrative_value": "narrative_value",
        "background": "background",
    },
    "relationships": {
        "relationship_id": "relationship_id",
        "stage": "stage",
        "party_a_id": "party_a_id",
        "party_b_id": "party_b_id",
        "relation_label": "relation_label",
        "emotional_foundation": "emotional_foundation",
        "interaction_chemistry": "interaction_chemistry",
    },
    "factions": {
        "faction_id": "faction_id",
        "name": "name",
        "stage": "stage",
        # 老形状的 `nature` 是「势力性质的一句话」，投影时它就是 doctrine
        # （`to_legacy_dict` 里 `"nature": f.doctrine or f.purpose`），不是类型。
        # 原来映射到 `faction_type`，整段话被塞进 varchar(64)，审计写回直接 500：
        # 「value too long for type character varying(64)」。
        # 顺序也重要：`doctrine` 排在后面，正本值优先。
        "nature": "doctrine",
        "faction_type": "faction_type",
        "doctrine": "doctrine",
        "social_status": "social_status",
        "influence_scope": "narrative_value",
        # 排在 influence_scope 之后：两者都写 narrative_value，正本优先。
        "narrative_value": "narrative_value",
        "purpose": "purpose",
        "base_location_id": "base_location_id",
        "structure": "structure",
        "methods": "methods",
        "limitations": "limitations",
    },
    "locations": {
        "location_id": "location_id",
        "name": "name",
        "stage": "stage",
        "location_type": "location_type",
        "terrain_and_climate": "terrain_and_climate",
        "strategic_value": "strategic_value",
        "sensory_detail": "sensory_detail",
        "stable_features": "stable_features",
        "access_conditions": "access_conditions",
        "connected_location_ids": "connected_location_ids",
        "related_rule_ids": "related_rule_ids",
    },
    "items": {
        "item_id": "item_id",
        "name": "name",
        "stage": "stage",
        "item_type": "item_type",
        "physical_appearance": "physical_appearance",
        "abnormal_detail": "abnormal_detail",
        "inherent_properties": "inherent_properties",
        "narrative_value": "narrative_value",
        "origin": "origin",
        "usage_conditions": "usage_conditions",
        "limitations": "limitations",
        "related_rule_ids": "related_rule_ids",
    },
    "mysteries": {
        "mystery_id": "mystery_id",
        "stage": "stage",
        "title": "title",
        "question": "question",
        "truth_summary": "truth_summary",
        "reveal_stage": "reveal_stage",
        "decision_deadline_chapter": "decision_deadline_chapter",
        "reveal_plan": "reveal_plan",
        "must_hide_until_reveal": "must_hide_until_reveal",
    },
}

#: 旧形状的数组键 -> 模块名。
_LEGACY_ARRAY_KEY: dict[str, str] = {
    "rules": "rules",
    "power_systems": "power_systems",
    "characters": "characters",
    "relationships": "relationships",
    "factions": "factions",
    "locations": "locations",
    "items": "key_items",
    "mysteries": "mystery_registry",
}


def _patches_from_legacy(document: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """把旧形状文档转成「只看旧字段」的实体补丁。"""
    out: dict[str, list[dict[str, Any]]] = {module: [] for module in BIBLE_MODULES}

    # 世界：单例，从 world 顶层取。
    world = document.get("world") if isinstance(document.get("world"), dict) else {}
    world_patch: dict[str, Any] = {}
    # 按映射表逐字段取，而不是只认 background/name 两个键：`world_type` /
    # `era` / `civilization` / `spatial_structure` / `environment` 早就在映射表里
    # 登记过，但这里漏了就等于「界面上能改、保存后静默丢失」——刷新一次又变回
    # 旧值，作者会以为是自己没保存上。
    for legacy_key, target in _LEGACY_FIELD_MAP["worlds"].items():
        if legacy_key in world:
            world_patch[target] = world[legacy_key]
    background = world.get("background") or world.get("setting")
    if background is not None and not str(world_patch.get("core_premise") or "").strip():
        # 老形状没有独立的 `core_premise`，只能从 background 截一段顶上。
        # 现在 core_premise 是独立字段，作者改过的值不能被 background 覆盖。
        world_patch["core_premise"] = (str(background)[:200] or "").strip()
    if world_patch:
        world_patch["world_id"] = world.get("world_id") or "world_01"
        out["worlds"].append(world_patch)

    for module, array_key in _LEGACY_ARRAY_KEY.items():
        items = document.get(array_key)
        # 规则在旧形状里挂在 `world.world_rules` 下（v3 里是独立模块）。
        # 只认顶层 `rules` 的话 `_patches_from_legacy` 对规则永远产出 0 条补丁，
        # 界面上改规则看着保存成功、刷新一次又复原。
        if items is None and module == "rules":
            world_block = document.get("world")
            if isinstance(world_block, dict):
                items = world_block.get("world_rules")
        if not isinstance(items, list):
            continue
        mapping = _LEGACY_FIELD_MAP[module]
        id_field = MODULE_ID_FIELD[module]
        for item in items:
            if not isinstance(item, dict):
                continue
            patch: dict[str, Any] = {}
            for legacy_key, target in mapping.items():
                if legacy_key not in item:
                    continue
                value = item[legacy_key]
                if target == "limitations":
                    # 有的形状给字符串（rules 的 `absolute_limits` 是「；」拼起来的），
                    # 有的给数组（factions / items 的 `limitations`）。一律 `[str(value)]`
                    # 会把数组变成「一个装着数组 repr 的字符串」，落库后读出来是
                    # `["['资源匮乏…', '规模小…']"]`，界面上就是一串方括号。
                    patch[target] = _split_text_list(value)
                else:
                    patch[target] = value
            if not patch:
                continue
            patch.setdefault(id_field, item.get(id_field))
            if patch.get(id_field):
                out[module].append(patch)

    # 关系的两个端点：旧数据可能只有 character_ids。
    for patch in out["relationships"]:
        ids = patch.get("character_ids")
        if isinstance(ids, list) and len(ids) >= 2:
            patch.setdefault("party_a_id", ids[0])
            patch.setdefault("party_b_id", ids[1])
        patch.pop("character_ids", None)

    # 人物声线：旧形状同时有 speech_style 与 voice_profile。
    for char, raw in zip(
        out["characters"],
        [c for c in (document.get("characters") or []) if isinstance(c, dict)],
    ):
        voice = raw.get("voice_profile")
        speech = raw.get("speech_style")
        if isinstance(voice, dict):
            merged = dict(voice)
            if speech and not merged.get("speech_style"):
                merged["speech_style"] = speech
            char["voice_profile"] = merged
        elif speech:
            char["voice_profile"] = {"speech_style": speech}

    return out


async def apply_legacy_document(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any],
    *,
    version: int | None = None,
) -> BibleAggregate | None:
    """把旧形状文档的改动补进实体表（作者编辑保存的入口）。

    只更新文档里**真实出现**的旧字段；v3 独有字段原样保留。作者手改过的字段
    （`field_sources`）同样跳过——扩写和迁移都不许覆盖作者。
    """
    bible = await get_bible(session, project_id, version) or await get_working_bible(session, project_id)
    if bible is None:
        return None
    patches = _patches_from_legacy(document)

    async with transaction(session):
        for module, items in patches.items():
            if module == "worlds":
                if not items:
                    continue
                id_field = MODULE_ID_FIELD[module]
                patch = items[0]
                await _update_entity(session, bible.id, module, id_field, patch)
                continue
            if not items:
                continue
            table = _TABLE[module]
            id_field = MODULE_ID_FIELD[module]
            incoming_ids = {str(patch.get(id_field)) for patch in items if patch.get(id_field)}
            for patch in items:
                eid = str(patch.get(id_field) or "")
                if not eid:
                    continue
                exists = await fetch_one(
                    session,
                    f"SELECT {id_field} FROM {table} WHERE bible_id = :bid AND {id_field} = :eid",
                    bid=bible.id,
                    eid=eid,
                )
                if exists:
                    await _update_entity(session, bible.id, module, id_field, patch)
                else:
                    await _insert_entity(session, bible.id, module, patch)
            # 文档里已删除的实体，库里的也要删，否则 UI 删了刷新又回来。
            if incoming_ids:
                await session.execute(
                    text(
                        f"DELETE FROM {table} WHERE bible_id = :bid "
                        f"AND {id_field} <> ALL(:keep)"
                    ),
                    {"bid": bible.id, "keep": list(incoming_ids)},
                )
        # 表级字段：常识基线与未决决策
        ckb = document.get("common_knowledge_baseline")
        if isinstance(ckb, list):
            await set_table_fields(session, bible.id, common_knowledge_baseline=[str(x) for x in ckb])
        unresolved = document.get("unresolved_items")
        if isinstance(unresolved, list):
            await set_table_fields(
                session,
                bible.id,
                open_decisions=[
                    {
                        "decision_id": str(item.get("decision_id") or f"dec_{idx:02d}"),
                        "question": str(item.get("item") or item.get("field") or ""),
                        "reason": str(item.get("reason") or ""),
                        # `impact` / `related_entity_ids` 是正本字段：每次都重建成
                        # 空串的话，作者在界面上写「这条未决卡住哪些卷」保存一次就没了。
                        "impact": str(item.get("impact") or ""),
                        "importance": str(item.get("importance") or "medium"),
                        "related_entity_ids": [
                            str(x) for x in (item.get("related_entity_ids") or [])
                        ],
                    }
                    for idx, item in enumerate(unresolved, start=1)
                    if isinstance(item, dict)
                ],
            )
    return await get_bible_by_id(session, bible.id)


async def _update_entity(
    session: AsyncSession,
    bible_id: str,
    module: str,
    id_field: str,
    patch: dict[str, Any],
) -> None:
    table = _TABLE[module]
    eid = str(patch.get(id_field) or "")
    if not eid:
        return
    existing = await fetch_one(
        session,
        f"SELECT field_sources FROM {table} WHERE bible_id = :bid AND {id_field} = :eid",
        bid=bible_id,
        eid=eid,
    )
    sources = (existing or {}).get("field_sources") or {}
    protected = {key for key, src in sources.items() if src in ("user_input", "confirmed")}
    values = {
        key: value
        for key, value in patch.items()
        if key != id_field and key in _columns(module) and key not in protected
    }
    values = _clip_texts(values, await _text_limits(session, module))
    if not values:
        return
    assignments = []
    params: dict[str, Any] = {"bid": bible_id, "eid": eid}
    for column, value in values.items():
        if _is_json_column(module, column):
            assignments.append(f"{column} = CAST(:{column} AS jsonb)")
            params[column] = None if value is None else json_dumps(value)
        else:
            assignments.append(f"{column} = :{column}")
            params[column] = value
    await session.execute(
        text(
            f"UPDATE {table} SET {', '.join(assignments)}, updated_at = now() "
            f"WHERE bible_id = :bid AND {id_field} = :eid"
        ),
        params,
    )


async def _insert_entity(
    session: AsyncSession, bible_id: str, module: str, patch: dict[str, Any]
) -> None:
    table = _TABLE[module]
    model_cls = MODULE_MODELS[module]
    try:
        entity = model_cls.model_validate(patch)
    except Exception:  # noqa: BLE001
        logger.info("bible_store: 新实体缺少必填字段，跳过 %s/%s", module, patch)
        return
    if module == "characters" and isinstance(entity, BibleCharacter):
        entity.narrative_anchor = _derive_anchor(entity)  # type: ignore[assignment]
    values = _row_values(module, entity)
    values = _clip_texts(values, await _text_limits(session, module))
    columns = [column for column in values if values[column] is not None]
    if not columns:
        return
    placeholders = [
        f"CAST(:{column} AS jsonb)" if _is_json_column(module, column) else f":{column}"
        for column in columns
    ]
    params: dict[str, Any] = {"bid": bible_id}
    params.update({column: values[column] for column in columns})
    await session.execute(
        text(
            f"INSERT INTO {table} (bible_id, {', '.join(columns)}) "
            f"VALUES (:bid, {', '.join(placeholders)})"
        ),
        params,
    )


# ---------------------------------------------------------------------------
# 信封适配：`document_envelope` 在 doc_type == "bible" 时全部走这里
# ---------------------------------------------------------------------------
#: bibles.lifecycle_status -> 信封状态
_TO_ENVELOPE_STATUS = {
    "draft": "draft",
    "blueprint_ready": "draft",
    "expanded": "draft",
    "confirmed": "confirmed",
    "superseded": "outdated",
}
#: 信封状态 -> bibles.lifecycle_status
_TO_BIBLE_STATUS = {
    "draft": "draft",
    "confirmed": "confirmed",
    "outdated": "superseded",
}


async def envelope_version(
    session: AsyncSession, project_id: str, version: int
) -> Any:
    """把某一版 Bible 还原成 `DocumentVersionEnvelope`（旧路由此后不再读表）。"""
    from app.schemas.document_envelope import AuditCacheRecord, DocumentVersionEnvelope

    main = await fetch_one(
        session, "SELECT * FROM bibles WHERE project_id = :pid AND version = :ver",
        pid=project_id, ver=version,
    )
    if not main:
        return None
    aggregate = await _aggregate_from_main(session, main)
    audit_cache = None
    raw_cache = main.get("audit_cache")
    if isinstance(raw_cache, dict) and raw_cache:
        try:
            audit_cache = AuditCacheRecord.model_validate(raw_cache)
        except Exception:  # noqa: BLE001
            audit_cache = None
    # 信封状态只有 draft / confirmed 两档（见 `_TO_ENVELOPE_STATUS`），
    # 「骨架」和「已扩写」都被压成 draft。前端要判断「还需不需要扩写」就得看
    # 管线真正定的阶段，所以原样带在 data 里——不带的话，刷新一次页面就会把
    # 已经扩写好的圣经重新判成「阶段 2 / 2：补全」。
    data = aggregate.to_legacy_dict()
    data["lifecycle_status"] = str(main.get("lifecycle_status") or "draft")
    # 阶段同样要跟着数据走：界面靠它决定「扩写字段显示成待补清单」还是「显示成
    # 真的缺内容」。放在后端算，前端不必再维护第二套判据（两边判据一旦分叉，
    # 审计宽松、界面严格，作者会看到「已扩写」和一堆空字段同时出现）。
    data["phase"] = phase_of_aggregate(aggregate)
    return DocumentVersionEnvelope(
        project_id=str(main["project_id"]),
        doc_type="bible",
        version=int(main["version"]),
        lifecycle_status=_TO_ENVELOPE_STATUS.get(main.get("lifecycle_status") or "draft", "draft"),
        data=data,
        field_sources=dict(main.get("field_sources") or {}),
        dependencies=dict(main.get("dependencies") or {}),
        outdated_reason=main.get("outdated_reason"),
        audit_cache=audit_cache,
        created_at=main.get("created_at"),
        updated_at=main.get("updated_at"),
    )


async def save_envelope(session: AsyncSession, envelope: Any, *, replace: bool = False) -> Any:
    """把信封写进实体表。

    `replace=True` 表示「这份 data 就是该版本的完整内容」（重新生成 / 初始化）；
    否则按字段补丁处理，v3 独有字段（sensory_detail、narrative_value…）原样保留。
    """
    project_id = envelope.project_id
    version = int(envelope.version)
    status = _TO_BIBLE_STATUS.get(envelope.lifecycle_status or "draft", "draft")
    audit_cache = (
        envelope.audit_cache.model_dump(mode="json") if envelope.audit_cache else None
    )

    existing = await fetch_one(
        session, "SELECT id FROM bibles WHERE project_id = :pid AND version = :ver",
        pid=project_id, ver=version,
    )
    if existing is None:
        await create_bible(
            session,
            project_id,
            version=version,
            status=status,
            dependencies=dict(envelope.dependencies or {}),
            change_reason="信封首次写入",
        )
        replace = True

    if replace:
        groups = from_legacy_document(envelope.data if isinstance(envelope.data, dict) else {})
        current = await get_bible(session, project_id, version)
        if current is None:
            return envelope
        for module in BIBLE_MODULES:
            # 状态跟着内容走，不能无条件写 `expanded`：骨架被记成已扩写之后，
            # `_settle_lifecycle` 会把阶段判成 expanded，界面上的「补齐扩写」
            # 也永远不出现，作者以为扩写已经跑完了。
            await replace_module(
                session,
                current.id,
                module,
                groups[module],
                status=module_status_of(module, groups[module]),
            )
        await set_table_fields(
            session,
            current.id,
            common_knowledge_baseline=groups["_common_knowledge_baseline"],
            open_decisions=groups["_open_decisions"],
        )
        bible_id = current.id
    else:
        updated = await apply_legacy_document(
            session, project_id, envelope.data if isinstance(envelope.data, dict) else {},
            version=version,
        )
        if updated is None:
            return envelope
        bible_id = updated.id

    await set_field_sources(session, bible_id, dict(envelope.field_sources or {}))
    await sync_field_sources(session, bible_id, dict(envelope.field_sources or {}))
    # 草稿写入不能把管线定的阶段打回去。`patch_field` / `reset_working_draft`
    # 带的都是 `lifecycle_status="draft"`，照抄会把 `blueprint_ready` 覆盖成
    # `draft`——Genesis 闸门据此判定「这不是骨架」，于是拿扩写期字段去拦它
    # （hard_rules / must_hide_until_reveal / physical_appearance）。
    # 阶段只由 `_settle_lifecycle`（管线）和 `confirm_bible`（确认）改写。
    if status == "draft":
        row = await fetch_one(
            session, "SELECT lifecycle_status FROM bibles WHERE id = :bid", bid=bible_id
        )
        current_status = str((row or {}).get("lifecycle_status") or "")
        if current_status in {"blueprint_ready", "expanded", "confirmed"}:
            status = current_status
    await session.execute(
        text(
            "UPDATE bibles SET lifecycle_status = :status, audit_cache = CAST(:cache AS jsonb), "
            "dependencies = CAST(:deps AS jsonb), outdated_reason = :reason, updated_at = now() "
            "WHERE id = :bid"
        ),
        {
            "bid": bible_id,
            "status": status,
            "cache": json_dumps(audit_cache) if audit_cache else None,
            "deps": json_dumps(dict(envelope.dependencies or {})),
            "reason": envelope.outdated_reason,
        },
    )
    refreshed = await envelope_version(session, project_id, version)
    return refreshed or envelope


async def delete_version(session: AsyncSession, project_id: str, version: int) -> None:
    """放弃草稿：删掉该版本（实体行由 ON DELETE CASCADE 带走）。"""
    await session.execute(
        text("DELETE FROM bibles WHERE project_id = :pid AND version = :ver"),
        {"pid": project_id, "ver": version},
    )


async def sync_pointer(session: AsyncSession, project_id: str) -> None:
    """让 `project_doc_pointers(bible)` 与 `bibles` 版本号保持一致。

    指针表只存「当前工作/已确认是第几版」，不存内容；但生成管线直接写 `bibles`
    而不写指针，所以读之前必须先对齐，否则确认动作会去确认一个不存在的版本。

    用 upsert 而不是 UPDATE：指针行可能压根不存在（新项目、或只走过生成管线），
    只 UPDATE 会静默改零行，然后 `get_or_create_pointer` 再插一行 `working_version=1`
    ——又指回第一版。那就等于「同步了还是读到旧版本」。
    """
    row = await fetch_one(
        session,
        """
        SELECT COALESCE(MAX(version), 0) AS latest,
               COALESCE(MAX(version) FILTER (WHERE lifecycle_status = 'confirmed'), 0) AS confirmed
          FROM bibles WHERE project_id = :pid
        """,
        pid=project_id,
    )
    latest = int((row or {}).get("latest") or 0)
    confirmed = int((row or {}).get("confirmed") or 0)
    if latest == 0:
        return
    await session.execute(
        text(
            """
            INSERT INTO project_doc_pointers
                (project_id, doc_type, working_version, confirmed_version, updated_at)
            VALUES
                (:pid, 'bible', :latest, CASE WHEN :confirmed > 0 THEN :confirmed ELSE NULL END, NOW())
            ON CONFLICT (project_id, doc_type) DO UPDATE
               SET working_version = EXCLUDED.working_version,
                   confirmed_version = COALESCE(
                       EXCLUDED.confirmed_version,
                       project_doc_pointers.confirmed_version
                   ),
                   updated_at = NOW()
            """
        ),
        {"pid": project_id, "latest": latest, "confirmed": confirmed},
    )


# ---------------------------------------------------------------------------
# 路径（Contract 的 source_refs 落点）
# ---------------------------------------------------------------------------
def flatten_paths(aggregate: BibleAggregate | dict[str, Any], prefix: str = "bible") -> list[str]:
    """把聚合摊平成 `bible.characters.char_02.baseline_goal` 这类路径。

    数组不参与路径（下游会漂移），但允许引用到「组」：`bible.characters` 合法。
    """
    if isinstance(aggregate, BibleAggregate):
        node: Any = aggregate.to_legacy_dict()
    else:
        node = aggregate
    paths: list[str] = []

    def walk(value: Any, path: str) -> None:
        if path:
            paths.append(path)
        if isinstance(value, dict):
            for key, child in value.items():
                if path == prefix and key in ("bible_version", "_meta"):
                    continue
                walk(child, f"{path}.{key}")
        elif isinstance(value, list):
            for child in value:
                walk(child, path)

    walk(node, prefix)
    return sorted(set(paths))


async def assert_spec_ready(session: AsyncSession) -> None:
    """启动自检：规格与模型不漂移，且规格表里登记的版本存在。"""
    from app.services.bible_spec import BIBLE_BLUEPRINT_SPEC, validate_spec

    problems = validate_spec()
    if problems:
        raise RuntimeError("Bible 骨架规格与模型漂移：" + "；".join(problems))
    await session.execute(
        text(
            """
            INSERT INTO bible_blueprint_specs (spec_version, modules, is_active)
            VALUES (:ver, CAST(:modules AS jsonb), TRUE)
            ON CONFLICT (spec_version) DO UPDATE
               SET modules = EXCLUDED.modules, is_active = TRUE
            """
        ),
        {
            "ver": BIBLE_BLUEPRINT_SPEC["spec_version"],
            "modules": json_dumps(BIBLE_BLUEPRINT_SPEC["modules"]),
        },
    )
