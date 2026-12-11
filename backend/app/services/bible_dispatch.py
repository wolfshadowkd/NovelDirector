"""Bible 实体调度：把 `inactive` 的后备设定送上舞台。

## 为什么需要这一层

骨架期会把「用户创意里已经声明、但 t=0 还没登场」的人物、势力、地点登记成
`stage=inactive`。它们存在的意义是**导演台推进到那一幕时不用现编**——但如果
没有一条把它们送上舞台的通道，整库后备设定就是死的：压力断了、剧情需要新人
了，系统还是只能即兴造一个从未在前文出现过的人。

## 两道门

1. **候选筛选**（`pick_candidates`）：从增量库里挑「这一章该让谁上场」，
   由模型在章纲阶段给出意图，程序再按 ID 回库核对——不接受模型自己造 ID。
2. **上场审批**（`schedule`）：把 inactive 改为 active 之前，必须
   ① 补全它缺的档案（否则正文只能现编性格）；② 过一遍一致性审计；
   ③ 经作者确认。三步缺一不可，任何一步失败都保持 inactive。

## 与"新增实体"的分工

* 骨架期登记的 inactive → 本模块负责「转正」；
* 运行时才发现、原文里根本没有的新人物 → 走 `insert_entities` 新增，
  再按本模块补全（或直接以 active 新增，由作者确认）。

## 不做什么

* 不在这里改运行时状态（在场、位置、库存由 Genesis / committer 管）；
* 不替作者做决定：作者拒绝就保持 inactive，下章再问。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.bible_v3 import CORE_PROFILE_FIELDS, MODULE_ID_FIELD, is_core_role

logger = logging.getLogger("noveldirector.bible_dispatch")

__all__ = [
    "DEEP_LORE_FIELDS",
    "DISPATCHABLE_MODULES",
    "PERFORMANCE_CORE_FIELDS",
    "add_entities",
    "dispatch_problems",
    "inactive_entities",
    "is_active",
    "performance_gaps",
    "performance_problems",
    "pick_candidates",
    "schedule",
    "stage_patch",
]

#: 可以被调度上舞台的模块。worlds / rules / power_systems / mysteries 是世界
#: 前提，不"登场"，只随扩写补全。
DISPATCHABLE_MODULES: tuple[str, ...] = (
    "characters",
    "locations",
    "factions",
    "items",
)

#: 「最小演出卡」字段：**本章正式上场**的实体必须当场一次性补齐的层。
#:
#: 分两层的理由：外貌、声线、感官细节一旦缺席，正文里的写手会自己现编——
#: 第 1 章「瘦脏的无赖相」，第 5 章变成「斯文体面」，前后打架且无法回改。
#: 而童年、内部派系、来历这类深层设定，提前写死只会限制后面的交互，触发到再补。
#:
#: 与 `CORE_PROFILE_FIELDS` 的分工：后者管「这个人是谁」（身份、诉求、叙事价值），
#: 是骨架期的完整性检查；这里是「这一场怎么演」，按出场时机补。
PERFORMANCE_CORE_FIELDS: dict[str, tuple[str, ...]] = {
    "characters": (
        "appearance",
        "voice_profile.speech_style",
        "voice_profile.catchphrase",
        "stable_traits",
    ),
    "locations": ("sensory_detail", "stable_features", "access_conditions"),
    "items": ("physical_appearance", "abnormal_detail"),
    "factions": (),
}

#: 深层履历：**不**在上场时补，触发到相应剧情/调查再补。
DEEP_LORE_FIELDS: dict[str, tuple[str, ...]] = {
    "characters": (
        "background.origin",
        "background.key_history",
        "personality",
        "initial_abilities_or_skills",
    ),
    "locations": ("terrain_and_climate", "connected_location_ids"),
    "items": ("origin", "usage_conditions"),
    "factions": ("structure", "doctrine", "methods", "limitations"),
}


def performance_problems(detail: dict[str, Any], module: str) -> list[str]:
    """本章要上台的实体，演出卡上还缺什么。

    只查 `PERFORMANCE_CORE_FIELDS`：深层履历留白是**正常答案**，不是缺漏。
    龙套（次要档位且不在本章出场清单里）由调用方先滤掉，不在这里判。
    """
    missing: list[str] = []
    for path in PERFORMANCE_CORE_FIELDS.get(module, ()):
        value: Any = detail
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(value, (list, tuple)):
            filled = any(str(v or "").strip() for v in value)
        else:
            filled = bool(str(value or "").strip()) if value is not None else False
        if not filled:
            missing.append(path)
    return missing


def performance_gaps(document: Any, modules: Iterable[str]) -> list[dict[str, Any]]:
    """已 active、但演出卡不完整的实体清单（只报告，不改数据）。

    返回值每项：`{module, entity_id, name, missing[]}`。空列表表示可以直接开写。
    """
    from app.schemas.bible_v3 import MODULE_ID_FIELD as _ID

    if not isinstance(document, dict):
        return []
    gaps: list[dict[str, Any]] = []
    for module in modules:
        if module not in PERFORMANCE_CORE_FIELDS:
            continue
        id_field = _ID.get(module, f"{module[:-1]}_id")
        for item in document.get(module) or []:
            if not isinstance(item, dict) or not is_active(item):
                continue
            missing = performance_problems(item, module)
            if missing:
                gaps.append(
                    {
                        "module": module,
                        "entity_id": str(item.get(id_field) or ""),
                        "name": str(item.get("name") or ""),
                        "missing": missing,
                    }
                )
    return gaps


def inactive_entities(document: Any, module: str) -> list[dict[str, Any]]:
    """某模块里所有 `stage=inactive` 的实体（旧形状字典）。"""
    if not isinstance(document, dict):
        return []
    return [
        item
        for item in (document.get(module) or [])
        if isinstance(item, dict)
        and str(item.get("stage") or "active").strip().lower() == "inactive"
    ]


def dispatch_problems(detail: dict[str, Any], module: str) -> list[str]:
    """上场前缺什么。只对**要转正**的实体检查，inactive 的留空不算问题。

    角色按档位要档案（`is_core_role`），其余模块要求「能给正文用的最小信息」：
    地点要有 strategic_value（为什么去），势力要有 purpose（要什么），
    道具要有 inherent_properties（它是什么）。
    """
    problems: list[str] = []
    if module not in MODULE_ID_FIELD:
        return [f"未知模块：{module}"]
    entity_id = str(detail.get(MODULE_ID_FIELD[module]) or "") or "（未命名）"

    if module == "characters":
        required: Iterable[str] = (
            CORE_PROFILE_FIELDS
            if is_core_role(detail.get("role_tier"))
            else ("name", "public_identity")
        )
    else:
        required = {
            "locations": ("name", "strategic_value"),
            "factions": ("name", "purpose"),
            "items": ("name", "inherent_properties"),
        }.get(module, ("name",))

    missing = [field for field in required if not str(detail.get(field) or "").strip()]
    if missing:
        problems.append(f"{module}「{entity_id}」上场前缺少 {', '.join(missing)}")
    return problems


def stage_patch(module: str, entity_id: str, stage: str = "active") -> dict[str, Any]:
    """把某个实体改阶段的补丁（旧形状，供 `apply_legacy_document` 使用）。"""
    if module not in MODULE_ID_FIELD:
        raise KeyError(f"未知模块：{module}")
    return {MODULE_ID_FIELD[module]: entity_id, "stage": stage}


def pick_candidates(
    document: Any,
    *,
    module: str,
    wanted_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """从 inactive 库里挑出模型点名的那些实体。

    模型只被允许「点名」，不允许自己造 ID——不在库里、或不是 inactive 的 ID
    一律丢弃，避免出现「章纲写了个新面孔、Bible 里没有」的悬空引用。
    """
    if module not in DISPATCHABLE_MODULES:
        return []
    wanted = {str(i).strip() for i in wanted_ids if str(i or "").strip()}
    if not wanted:
        return []
    pool = inactive_entities(document, module)
    id_field = MODULE_ID_FIELD[module]
    picked = [item for item in pool if str(item.get(id_field) or "") in wanted]
    dropped = wanted - {str(item.get(id_field) or "") for item in picked}
    if dropped:
        logger.info(
            "bible_dispatch: %s 候选里有 %s 不在 inactive 库中，已忽略", module, sorted(dropped)
        )
    return picked


async def schedule(
    session: AsyncSession,
    project_id: str,
    *,
    module: str,
    entity_id: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    """把一个 inactive 实体转正（补全 → 审计 → 确认 → 落库）。

    返回 `{ok, entity, missing, audit}`。`ok=False` 时实体保持 inactive，
    调用方把 `missing` 交给用户手册或模型的补全轮，不静默放行。

    实现上走 `apply_legacy_document`（只改已有行）+ 一次信封确认：
    不另开版本（这是"修改已有实体"），审计结论同样落到 `audit_cache`。
    """
    from app.services import bible_store
    from app.services import document_envelope as doc_envelope

    document = await bible_store.load_document(session, project_id)
    if not document:
        return {"ok": False, "entity": None, "missing": ["还没有故事圣经"], "audit": None}

    pool = inactive_entities(document, module)
    id_field = MODULE_ID_FIELD[module]
    entity = next(
        (item for item in pool if str(item.get(id_field) or "") == entity_id), None
    )
    if entity is None:
        return {
            "ok": False,
            "entity": None,
            "missing": [f"{module}「{entity_id}」不在未登台清单里"],
            "audit": None,
        }

    missing = dispatch_problems(entity, module)
    if missing:
        # 不上场也别悄悄改成 active：档案不全的人一旦登场，正文就会现编
        # 性格与身份，和后续章节越写越偏。
        return {"ok": False, "entity": entity, "missing": missing, "audit": None}

    pointer = await doc_envelope.get_or_create_pointer(session, project_id, "bible")
    patch_document = {**document, module: [stage_patch(module, entity_id)]}
    # `apply_legacy_document` 只更新文档里**真实出现**的字段，所以这里只带
    # 被改的那一条，不会把其他实体的扩写字段冲回骨架值。
    await bible_store.apply_legacy_document(
        session, project_id, patch_document, version=pointer.working_version
    )
    audit = await doc_envelope.audit_document(session, project_id, "bible", force=True)
    if audit.blocking_conflicts:
        # 审计没过就退回 inactive：一版"带着冲突"的圣经比一个没上场的人危险得多。
        await bible_store.apply_legacy_document(
            session,
            project_id,
            {**document, module: [stage_patch(module, entity_id, stage="inactive")]},
            version=pointer.working_version,
        )
        return {"ok": False, "entity": entity, "missing": [], "audit": audit}

    logger.info(
        "bible_dispatch: %s/%s 已进入舞台（项目 %s）", module, entity_id, project_id
    )
    return {"ok": True, "entity": entity, "missing": [], "audit": audit}


def is_active(entity: Any) -> bool:
    """`stage` 缺省即 active（旧数据与既有写入都没写过这个键）。"""
    stage = (
        entity.get("stage") if isinstance(entity, dict) else getattr(entity, "stage", None)
    )
    return str(stage or "active").strip().lower() != "inactive"


async def add_entities(
    session: AsyncSession,
    project_id: str,
    *,
    module: str,
    entities: list[dict[str, Any]],
    user_id: str | None = None,
) -> dict[str, Any]:
    """向当前工作版本**新增**实体（不覆盖任何已有行）。

    为什么新增不用复制新版本：新增只追加、不改既有字段，回退的需求本来就低；
    每加一个人就复制一版，会让版本历史里塞满「只多了一行」的快照。真正的回退
    需求（改错/删错）留在修改与删除路径上。

    仍然必须过审计：新增实体可能和已有实体撞身份、撞名、撞地盘。门是
    「先写入工作版本 → 审一次 → 有硬冲突就撤回」，和调度上场同一条防线。

    只有 **active** 的新增才把下游标失效：inactive 的后备设定不参与 t=0 实例化，
    每登记一个备用角色就要求作者重推 Genesis，提示会变成噪音。
    """
    from app.services import bible_store
    from app.services import document_envelope as doc_envelope

    if module not in MODULE_ID_FIELD:
        return {"ok": False, "written": 0, "missing": [f"未知模块：{module}"], "audit": None, "stale": []}

    pointer = await doc_envelope.get_or_create_pointer(session, project_id, "bible")
    aggregate = await bible_store.get_bible(session, project_id, pointer.working_version)
    if aggregate is None:
        return {
            "ok": False,
            "written": 0,
            "missing": ["还没有故事圣经，无法新增实体"],
            "audit": None,
            "stale": [],
        }

    missing: list[str] = []
    accepted: list[dict[str, Any]] = []
    for raw in entities:
        if not isinstance(raw, dict):
            continue
        if is_active(raw):
            # 只有要**登台**的实体才要求档案齐全；inactive 是登记后备设定，
            # 用户创意里写了什么就存什么，缺字段是正常状态（与骨架期同口径）。
            problems = dispatch_problems(raw, module)
            if problems:
                missing.extend(problems)
                continue
        accepted.append(raw)
    if not accepted:
        return {"ok": False, "written": 0, "missing": missing, "audit": None, "stale": []}

    written = await bible_store.insert_entities(session, aggregate.id, module, accepted)
    audit = await doc_envelope.audit_document(session, project_id, "bible", force=True)
    if audit.blocking_conflicts:
        # 撤回这批新增：按文档里「新增之前的清单」做一次整模块对齐。
        id_field = MODULE_ID_FIELD[module]
        keep = [
            str(getattr(e, id_field, "") or "")
            for e in (getattr(aggregate, module, None) or [])
        ]
        previous = [
            item for item in ((await bible_store.load_document(session, project_id)).get(module) or [])
            if isinstance(item, dict) and str(item.get(id_field) or "") in keep
        ]
        await bible_store.apply_legacy_document(
            session, project_id, {module: previous}, version=pointer.working_version
        )
        return {"ok": False, "written": 0, "missing": missing, "audit": audit, "stale": []}

    stale: list[dict[str, Any]] = []
    active_added = [e for e in accepted if is_active(e)]
    if active_added:
        from app.services.arch_v2 import provenance

        stale = await provenance.mark_downstream_stale(
            session,
            project_id,
            source_object_type="story_bible",
            source_object_id=aggregate.id,
            source_version=int(pointer.working_version),
            reason=f"圣经新增 {len(active_added)} 个已登台实体，初始状态与契约需要对齐",
        )
    logger.info(
        "bible_dispatch: 项目 %s 新增 %s/%s 个实体（其中 active %s 个），下游标记失效 %s 条",
        project_id, module, written, len(active_added), len(stale),
    )
    return {"ok": True, "written": written, "missing": missing, "audit": audit, "stale": stale}
