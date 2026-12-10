from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Tuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, Forbidden, HardValidationFailed, NotFound
from app.db.session import fetch_one
from app.schemas.document_envelope import (
    AiReviseRequest,
    ApplyRevisionRequest,
    AuditCacheRecord,
    AuditIssue,
    AuditReport,
    CascadeSuggestion,
    ConfirmDocRequest,
    DocType,
    DocumentVersionEnvelope,
    FieldPatchRequest,
    ProjectDocPointer,
    RevisionPreview,
)
from app.services.common import json_dumps
from app.services import bible_audit, bible_spec, bible_store, genesis as genesis_service, kernel_audit
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.document_envelope")

DOC_DEPENDENCY_GRAPH: dict[DocType, list[DocType]] = {
    "kernel": [],
    "bible": ["kernel"],
    "genesis": ["kernel", "bible"],
    "contract": ["kernel", "bible", "genesis"],
    "architecture": ["kernel", "bible", "genesis", "contract"],
    "blueprint": ["kernel", "bible", "genesis", "contract", "architecture"],
}

SEMANTIC_ID_KEYS = (
    "id",
    "character_id",
    "faction_id",
    "location_id",
    "item_id",
    "mystery_id",
    "rule_id",
    "system_id",
    "payoff_id",
    "question_id",
    "relationship_id",
)


def compute_content_hash(data: Any) -> str:
    serialized = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_audit_hash(
    doc_type: DocType, data: Any, genesis: dict[str, Any] | None = None
) -> str:
    """审计缓存的指纹。

    Bible 审计会把已确认的 Genesis 发给模型做一致性对照，所以 Genesis 也是
    审计输入的一部分：作者重推了初始状态、圣经原文没动，旧结论同样过期。
    只要 Genesis 已经生成就纳入，与阶段无关——开局包在骨架期已同时生成了
    Genesis。Genesis 还不存在时传 None，指纹只由圣经内容决定。
    其它文档没有这个上游。
    """
    if doc_type == "bible" and genesis is not None:
        return compute_content_hash({"document": data, "genesis": genesis})
    return compute_content_hash(data)


def get_field_by_path(data: Any, path: str) -> Any:
    """按点号或语义 ID 获取字段值。支持 `tier_system[3]` 这类下标。"""
    if not path:
        return data
    curr = data
    for part in path.split("."):
        curr = _descend(curr, part)
        if curr is _MISSING:
            return None
    return curr


def set_field_by_path(data: Any, path: str, new_value: Any) -> Tuple[Any, bool]:
    """按点号或语义 ID 设置字段值（原地修改并返回成功标记）。"""
    if not path:
        return new_value, True
    parts = path.split(".")
    curr = data
    for part in parts[:-1]:
        nxt = _descend(curr, part)
        # 中间层是 `null` 与「键不存在」一样算没有落脚点：v3 的子结构
        # （`voice_profile` / `background` / `civilization` / `structure`…）在骨架期
        # 就是 null，作者点开子字段编辑时得先补一个空对象出来。不补的话整次
        # 保存会直接判「无法定位路径」，界面上就是点了没反应。
        if nxt is _MISSING or nxt is None:
            # 缺失的字典键按老行为补出来；带下标的路径补不出来，直接失败。
            key, sel = _parse_part(part)
            if isinstance(curr, dict) and sel is None:
                curr[key] = {}
                curr = curr[key]
                continue
            return data, False
        curr = nxt

    key, sel = _parse_part(parts[-1])
    if isinstance(curr, dict):
        if sel is None:
            curr[key] = new_value
            return data, True
        target = curr.get(key)
        if isinstance(target, list):
            index = _selector_index(target, sel)
            if index is not None:
                target[index] = new_value
                return data, True
        return data, False
    if isinstance(curr, list) and sel is not None:
        index = _selector_index(curr, sel)
        if index is not None:
            curr[index] = new_value
            return data, True
    return data, False


def resolve_field_slot(data: Any, path: str) -> Tuple[Any, str, int | None] | None:
    """把路径解析成「父容器 + 键 + 下标」。

    同一条字段常有多种写法（`power_systems.sys_01` / `power_systems[0]` /
    `characters[char_x].appearance`），比对两条路径是不是同一个字段时，比字符串
    不如比它们落到的槽位。通配路径（`characters[*].x`）没有单一槽位，返回 None。
    """
    if not path:
        return None
    expanded = expand_field_paths(data, path)
    if len(expanded) != 1:
        return None
    parts = expanded[0].split(".")
    curr = data
    for part in parts[:-1]:
        curr = _descend(curr, part)
        if curr is _MISSING:
            return None
    key, sel = _parse_part(parts[-1])
    if isinstance(curr, dict):
        return curr, key, sel if isinstance(sel, int) else None
    if isinstance(curr, list) and isinstance(sel, int):
        return curr, "", sel
    return None


_INDEXED_PART = re.compile(r"^(?P<name>[^\[\]]+)\[(?P<sel>[^\[\]]+)\]$")
_MISSING = object()


def _parse_part(part: str) -> Tuple[str, int | str | None]:
    """`tier_system[3]` → ("tier_system", 3)；`characters[char_x]` → ("characters", "char_x")；
    `characters[*]` → ("characters", "*")；普通键 → (part, None)。"""
    m = _INDEXED_PART.match(part)
    if not m:
        return part, None
    sel = m.group("sel").strip()
    if sel == "*":
        return m.group("name"), "*"
    if sel.isdigit():
        return m.group("name"), int(sel)
    return m.group("name"), sel


def _selector_index(items: list, sel: int | str | None) -> int | None:
    if sel is None or sel == "*":
        return None
    if isinstance(sel, int):
        return sel if -len(items) <= sel < len(items) else None
    for index, item in enumerate(items):
        if isinstance(item, dict) and any(item.get(k) == sel for k in SEMANTIC_ID_KEYS):
            return index
    return None


def _descend(curr: Any, part: str) -> Any:
    """走一层：字典按键、列表按语义 ID，末尾的 `[n]` / `[id]` 取元素。走不到返回 `_MISSING`。"""
    key, sel = _parse_part(part)
    if isinstance(curr, dict):
        if key not in curr:
            return _MISSING
        nxt = curr[key]
    elif isinstance(curr, list):
        nxt = _MISSING
        for item in curr:
            if isinstance(item, dict):
                for id_key in SEMANTIC_ID_KEYS:
                    if item.get(id_key) == key:
                        nxt = item
                        break
            if nxt is not _MISSING:
                break
        if nxt is _MISSING:
            return _MISSING
    else:
        return _MISSING

    if sel is None:
        return nxt
    if not isinstance(nxt, list):
        return _MISSING
    index = _selector_index(nxt, sel)
    if index is None:
        return _MISSING
    return nxt[index]


def expand_field_paths(data: Any, path: str) -> list[str]:
    """把一条路径展开成它能落到的**具体**字段路径。

    `characters[*].speech_style` → 每个角色的 `speech_style`；
    `characters[char_x].appearance` → `characters.char_x.appearance`；
    普通路径原样返回（能定位到时）。定位不到返回空列表。
    """
    if not path:
        return []
    prefixes: list[str] = [""]
    nodes: list[Any] = [data]
    for part in path.split("."):
        if part == "*":
            # `characters.*.speech_style`：整段就是通配，展开成每一个元素
            next_prefixes = []
            next_nodes = []
            for prefix, node in zip(prefixes, nodes):
                if not isinstance(node, list):
                    continue
                for index, item in enumerate(node):
                    sid = _semantic_id(item)
                    next_prefixes.append(f"{prefix}.{sid}" if sid else f"{prefix}[{index}]")
                    next_nodes.append(item)
            prefixes, nodes = next_prefixes, next_nodes
            if not prefixes:
                return []
            continue
        key, sel = _parse_part(part)
        next_prefixes: list[str] = []
        next_nodes: list[Any] = []
        for prefix, node in zip(prefixes, nodes):
            if isinstance(node, dict):
                if key not in node:
                    continue
                child = node[key]
            elif isinstance(node, list):
                index = _selector_index(node, key)
                if index is None:
                    continue
                child = node[index]
            else:
                continue
            seg = f"{prefix}.{key}" if prefix else key
            if sel is None:
                next_prefixes.append(seg)
                next_nodes.append(child)
                continue
            if not isinstance(child, list):
                continue
            if sel == "*":
                for index, item in enumerate(child):
                    sid = _semantic_id(item)
                    next_prefixes.append(f"{seg}.{sid}" if sid else f"{seg}[{index}]")
                    next_nodes.append(item)
                continue
            index = _selector_index(child, sel)
            if index is None:
                continue
            sid = _semantic_id(child[index])
            next_prefixes.append(f"{seg}.{sid}" if sid else f"{seg}[{index}]")
            next_nodes.append(child[index])
        prefixes, nodes = next_prefixes, next_nodes
        if not prefixes:
            return []
    return prefixes


def _semantic_id(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for id_key in SEMANTIC_ID_KEYS:
        value = item.get(id_key)
        if isinstance(value, str) and value:
            return value
    return None


# ---------------------------------------------------------------------------
# Pointer and Envelope Persistence
# ---------------------------------------------------------------------------

async def get_or_create_pointer(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> ProjectDocPointer:
    row = await fetch_one(
        session,
        """
        SELECT project_id, doc_type, confirmed_version, working_version, updated_at
        FROM project_doc_pointers
        WHERE project_id = :project_id AND doc_type = :doc_type
        """,
        project_id=project_id,
        doc_type=doc_type,
    )
    if row:
        return ProjectDocPointer(
            project_id=str(row["project_id"]),
            doc_type=row["doc_type"],
            confirmed_version=row["confirmed_version"],
            working_version=row["working_version"],
            updated_at=row["updated_at"],
        )

    await session.execute(
        text(
            """
            INSERT INTO project_doc_pointers (project_id, doc_type, working_version, updated_at)
            VALUES (:project_id, :doc_type, 1, NOW())
            ON CONFLICT (project_id, doc_type) DO NOTHING
            """
        ),
        {"project_id": project_id, "doc_type": doc_type},
    )
    return ProjectDocPointer(
        project_id=project_id,
        doc_type=doc_type,
        confirmed_version=None,
        working_version=1,
    )


async def get_envelope_version(
    session: AsyncSession, project_id: str, doc_type: DocType, version: int
) -> DocumentVersionEnvelope | None:
    # Bible v3：权威存储在 `bibles` + 实体表，信封只是视图。
    if doc_type == "bible":
        return await bible_store.envelope_version(session, project_id, version)
    row = await fetch_one(
        session,
        """
        SELECT project_id, doc_type, version, lifecycle_status, data,
               field_sources, dependencies, outdated_reason, audit_cache,
               created_at, updated_at
        FROM project_document_versions
        WHERE project_id = :project_id AND doc_type = :doc_type AND version = :version
        """,
        project_id=project_id,
        doc_type=doc_type,
        version=version,
    )
    if not row:
        return None

    audit_cache_data = row["audit_cache"]
    audit_cache = (
        AuditCacheRecord.model_validate(audit_cache_data)
        if audit_cache_data and isinstance(audit_cache_data, dict)
        else None
    )

    return DocumentVersionEnvelope(
        project_id=str(row["project_id"]),
        doc_type=row["doc_type"],
        version=row["version"],
        lifecycle_status=row["lifecycle_status"],
        data=row["data"] or {},
        field_sources=row["field_sources"] or {},
        dependencies=row["dependencies"] or {},
        outdated_reason=row["outdated_reason"],
        audit_cache=audit_cache,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def get_working_pointer(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> ProjectDocPointer:
    """读工作指针；bible 先与 `bibles` 的最新版本对齐。

    生成管线直接往 `bibles` 写新版本、不碰指针表。谁要是拿裸指针去读版本，
    就会读到旧的那一版（骨架），扩写好的字段看起来「没更新」，确认动作也会
    确认到旧版。这里把对齐收成一个入口，免得每个读点各写一遍、漏一个就复发。
    """
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if doc_type == "bible":
        await bible_store.sync_pointer(session, project_id)
        pointer = await get_or_create_pointer(session, project_id, doc_type)
    return pointer


async def get_working_envelope(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> DocumentVersionEnvelope:
    pointer = await get_working_pointer(session, project_id, doc_type)
    envelope = await get_envelope_version(
        session, project_id, doc_type, pointer.working_version
    )
    if not envelope:
        # 自动从项目 setup_state 提取初始草稿数据，保证向导流程平滑过渡
        row = await fetch_one(
            session,
            "SELECT seed_idea, setup_state FROM projects WHERE id = :project_id",
            project_id=project_id,
        )
        data: dict[str, Any] = {}
        # `FieldSource` 这个类型从来不存在（注解因 `from __future__ import annotations`
        # 从不求值，所以一直没炸）。这里就是 `compute_initial_field_sources` 的返回形状。
        field_sources: dict[str, Any] = {}
        if row:
            setup = row.get("setup_state") or {}
            drafts = setup.get("drafts") or {} if isinstance(setup, dict) else {}
            if doc_type == "kernel":
                raw_k = drafts.get("kernel")
                if isinstance(raw_k, dict) and raw_k:
                    data = raw_k
                    field_sources = compute_initial_field_sources("kernel", data)
            elif doc_type == "bible":
                raw_b = drafts.get("bible")
                if isinstance(raw_b, dict) and raw_b:
                    data = raw_b
                    field_sources = compute_initial_field_sources("bible", data)

        envelope = DocumentVersionEnvelope(
            project_id=project_id,
            doc_type=doc_type,
            version=pointer.working_version,
            lifecycle_status="draft",
            data=data,
            field_sources=field_sources,
            dependencies={},
        )
        await save_envelope(session, envelope, replace=True)
    return envelope


async def fork_working_draft(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    pointer: ProjectDocPointer,
    envelope: DocumentVersionEnvelope,
) -> DocumentVersionEnvelope:
    """当前工作版本就是已确认版本时，先 fork 一份草稿再改。

    直接改已确认的那一版会让「确认过的快照」被就地篡改，下游引用它的版本号
    却不变——那是最难查的一类不一致。
    """
    if pointer.confirmed_version is None or pointer.working_version != pointer.confirmed_version:
        return envelope
    new_version = pointer.confirmed_version + 1
    await session.execute(
        text(
            """
            UPDATE project_doc_pointers
            SET working_version = :new_version, updated_at = NOW()
            WHERE project_id = :project_id AND doc_type = :doc_type
            """
        ),
        {"project_id": project_id, "doc_type": doc_type, "new_version": new_version},
    )
    pointer.working_version = new_version
    return DocumentVersionEnvelope(
        project_id=project_id,
        doc_type=doc_type,
        version=new_version,
        lifecycle_status="draft",
        data=copy.deepcopy(envelope.data),
        field_sources=copy.deepcopy(envelope.field_sources),
        dependencies=copy.deepcopy(envelope.dependencies),
        outdated_reason=None,
    )


def log_document_persist(
    envelope: DocumentVersionEnvelope,
    status: str = "SUCCESS",
) -> None:
    sources_str = json.dumps(envelope.field_sources or {}, indent=2, ensure_ascii=False)
    data_str = json.dumps(envelope.data or {}, indent=2, ensure_ascii=False)
    msg = (
        "\n================================================================================\n"
        "[DOCUMENT PERSIST]\n"
        f"doc_type={envelope.doc_type}\n"
        f"version={envelope.version}\n"
        f"lifecycle_status={envelope.lifecycle_status}\n\n"
        f"field_sources:\n{sources_str}\n\n"
        f"data:\n{data_str}\n\n"
        f"status={status}\n"
        "================================================================================"
    )
    logger.info(msg)
    try:
        logging.getLogger("noveldirector.llm").info(msg)
    except Exception:
        pass


async def save_envelope(
    session: AsyncSession, envelope: DocumentVersionEnvelope, *, replace: bool = False
) -> DocumentVersionEnvelope:
    if isinstance(envelope.data, dict) and "lifecycle_status" in envelope.data:
        envelope.data = {k: v for k, v in envelope.data.items() if k != "lifecycle_status"}
    # Bible v3：写进 `bibles` + 实体表，不再落 `project_document_versions`。
    if envelope.doc_type == "bible":
        return await bible_store.save_envelope(session, envelope, replace=replace)
    audit_cache_dict = (
        envelope.audit_cache.model_dump(mode="json")
        if envelope.audit_cache
        else None
    )
    try:
        await session.execute(
            text(
                """
                INSERT INTO project_document_versions (
                    project_id, doc_type, version, lifecycle_status,
                    data, field_sources, dependencies, outdated_reason,
                    audit_cache, updated_at
                ) VALUES (
                    :project_id, :doc_type, :version, :lifecycle_status,
                    CAST(:data AS jsonb), CAST(:field_sources AS jsonb), CAST(:dependencies AS jsonb),
                    :outdated_reason, CAST(:audit_cache AS jsonb), NOW()
                )
                ON CONFLICT (project_id, doc_type, version) DO UPDATE SET
                    lifecycle_status = EXCLUDED.lifecycle_status,
                    data = EXCLUDED.data,
                    field_sources = EXCLUDED.field_sources,
                    dependencies = EXCLUDED.dependencies,
                    outdated_reason = EXCLUDED.outdated_reason,
                    audit_cache = EXCLUDED.audit_cache,
                    updated_at = NOW()
                """
            ),
            {
                "project_id": envelope.project_id,
                "doc_type": envelope.doc_type,
                "version": envelope.version,
                "lifecycle_status": envelope.lifecycle_status,
                "data": json_dumps(envelope.data),
                "field_sources": json_dumps(envelope.field_sources),
                "dependencies": json_dumps(envelope.dependencies),
                "outdated_reason": envelope.outdated_reason,
                "audit_cache": json_dumps(audit_cache_dict) if audit_cache_dict else None,
            },
        )
        log_document_persist(envelope, status="SUCCESS")
    except Exception:
        log_document_persist(envelope, status="FAILED")
        raise
    return envelope


# ---------------------------------------------------------------------------
# Initial Tagging Rules (Section I.4)
# ---------------------------------------------------------------------------

#: 语义上就是「作者事实」的路径：不是靠来源标记推出来的，而是这个字段的契约
#: 定义——must_preserve 写的就是作者明确要求保住的东西，AI 改它等于改作者的设定。
#:
#: 与 `field_sources` 分开，是因为两者回答的是不同问题：
#: - `field_sources` 记「这条是谁写进来的」，只能由真实动作（作者手动编辑）产生；
#: - 这里是「这条按定义属于作者」，与谁敲的键盘无关。
#: 混在一起就会重演这次的 bug：AI 自己推演出的 must_avoid 被标成 user_input，
#: 界面上写着「用户原文」，实际上作者从没说过这句话。
SEMANTIC_USER_FACTS: frozenset[str] = frozenset({"creative_boundaries.must_preserve"})


def is_protected_field(field_path: str, sources: dict[str, str] | None = None) -> bool:
    """这个字段能不能被 AI 改写：作者亲手改过，或按定义属于作者。"""
    if field_path in SEMANTIC_USER_FACTS:
        return True
    return (sources or {}).get(field_path) == "user_input"


def protected_paths(sources: dict[str, str] | None) -> list[str]:
    """交给模型的受保护路径清单（含语义保护）。"""
    out = [path for path, src in (sources or {}).items() if src == "user_input"]
    for path in SEMANTIC_USER_FACTS:
        if path not in out:
            out.append(path)
    return out


def _first_text(*values: Any) -> Any:
    """取第一个有内容的值（空串 / None / 空列表都跳过）。"""
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, tuple)) and not value:
            continue
        return value
    return None


def compute_initial_field_sources(
    doc_type: DocType, data: dict[str, Any], user_supplements: list[str] | None = None
) -> dict[str, str]:
    """文档刚生成时的来源标记。

    整份文档都是模型写的，所以**一条都不标**：把模型写的内容标成 `user_input`
    是在撒谎，后果是界面上写着「用户原文」、AI 修复时又被自己的假标记挡住。

    旧实现在这里给 Bible 塞了一串「用户补充信息」原文当 key——那不是字段路径，
    下游 `is_protected_field` 永远匹配不上，只会让 `field_sources` 里多出一堆
    垃圾。Bible 的逐字段来源改由作者真实编辑动作产生（`FieldPatchRequest`）。
    """
    _ = doc_type, data, user_supplements
    return {}


async def initialize_document_envelope(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    data: dict[str, Any],
    dependencies: dict[str, int] | None = None,
    user_supplements: list[str] | None = None,
) -> DocumentVersionEnvelope:
    if isinstance(data, dict) and "lifecycle_status" in data:
        data = {k: v for k, v in data.items() if k != "lifecycle_status"}
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    initial_sources = compute_initial_field_sources(doc_type, data, user_supplements)

    envelope = DocumentVersionEnvelope(
        project_id=project_id,
        doc_type=doc_type,
        version=pointer.working_version,
        lifecycle_status="draft",
        data=data,
        field_sources=initial_sources,
        dependencies=dependencies or {},
        outdated_reason=None,
    )
    return await save_envelope(session, envelope, replace=True)


async def reset_working_draft(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    data: dict[str, Any],
    user_supplements: list[str] | None = None,
) -> DocumentVersionEnvelope:
    """全量更新/重新生成草稿数据并重置 field_sources 与 audit_cache。"""
    if isinstance(data, dict) and "lifecycle_status" in data:
        data = {k: v for k, v in data.items() if k != "lifecycle_status"}
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.confirmed_version is not None and pointer.working_version == pointer.confirmed_version:
        new_version = pointer.confirmed_version + 1
        await session.execute(
            text(
                """
                UPDATE project_doc_pointers
                SET working_version = :new_ver, updated_at = NOW()
                WHERE project_id = :project_id AND doc_type = :doc_type
                """
            ),
            {"project_id": project_id, "doc_type": doc_type, "new_ver": new_version},
        )
        pointer.working_version = new_version
    else:
        new_version = pointer.working_version

    sources = compute_initial_field_sources(doc_type, data, user_supplements)
    envelope = DocumentVersionEnvelope(
        project_id=project_id,
        doc_type=doc_type,
        version=new_version,
        lifecycle_status="draft",
        data=data,
        field_sources=sources,
        dependencies={},
        audit_cache=None,
    )
    return await save_envelope(session, envelope, replace=True)


# ---------------------------------------------------------------------------
# Layer 1 Deterministic Validation
# ---------------------------------------------------------------------------

def run_layer1_validation(doc_type: DocType, data: dict[str, Any], is_patch: bool = False) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    if doc_type == "kernel":
        # 用户在草稿阶段手动清空字段允许保存；仅在最终审计与确认时校验核心必填
        if not is_patch:
            if not data.get("story_premise"):
                issues.append(AuditIssue(field_paths=["story_premise"], issue="故事核心前提不能为空"))
            protagonist = data.get("protagonist_core") or {}
            if not protagonist.get("primary_goal"):
                issues.append(AuditIssue(field_paths=["protagonist_core.primary_goal"], issue="主角贯穿全书的核心行动目标不可为空"))
    elif doc_type == "bible":
        chars = data.get("characters") or []
        char_ids = {c.get("character_id") for c in chars if isinstance(c, dict) and c.get("character_id")}
        # 关系两端可以是人物，也可以是势力（「许安是规则司的人」）。只认角色
        # 档案会让这四种合法关系被判成硬冲突，下游还被告知去「修」它——
        # 修法只有两种：把势力 ID 改成某个角色 ID（凭空造出一段关系），
        # 或整条关系删掉（丢掉角色与组织的关系）。这两种都是把对的改错。
        faction_ids = {
            f.get("faction_id")
            for f in (data.get("factions") or [])
            if isinstance(f, dict) and f.get("faction_id")
        }
        known_ids = char_ids | faction_ids
        rels = data.get("relationships") or []
        for idx, r in enumerate(rels):
            if isinstance(r, dict):
                pa = r.get("party_a_id")
                pb = r.get("party_b_id")
                cids = r.get("character_ids") or []
                check_ids = cids if cids else ([pa, pb] if pa and pb else [])
                for cid in check_ids:
                    if cid and cid not in known_ids:
                        issues.append(
                            AuditIssue(
                                field_paths=[f"relationships.{r.get('relationship_id', f'rel_{idx}')}"],
                                issue=f"人物关系引用的角色/势力ID '{cid}' 不存在于角色档案与势力列表中",
                            )
                        )
    return issues


# ---------------------------------------------------------------------------
# Field Patching
# ---------------------------------------------------------------------------

async def patch_field(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    req: FieldPatchRequest,
) -> tuple[DocumentVersionEnvelope, list[dict[str, str]]]:
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.working_version != req.expected_working_version:
        raise Conflict(
            f"版本冲突：当前工作版本为 v{pointer.working_version}，期望为 v{req.expected_working_version}"
        )

    envelope = await get_working_envelope(session, project_id, doc_type)

    # 乐观锁 / 自动 Fork 新版本草稿
    if pointer.confirmed_version is not None and pointer.working_version == pointer.confirmed_version:
        new_version = pointer.confirmed_version + 1
        envelope = DocumentVersionEnvelope(
            project_id=project_id,
            doc_type=doc_type,
            version=new_version,
            lifecycle_status="draft",
            data=copy.deepcopy(envelope.data),
            field_sources=copy.deepcopy(envelope.field_sources),
            dependencies=copy.deepcopy(envelope.dependencies),
            outdated_reason=None,
        )
        await session.execute(
            text(
                """
                UPDATE project_doc_pointers
                SET working_version = :new_version, updated_at = NOW()
                WHERE project_id = :project_id AND doc_type = :doc_type
                """
            ),
            {"project_id": project_id, "doc_type": doc_type, "new_version": new_version},
        )
        pointer.working_version = new_version

    # 更新值
    old_val = get_field_by_path(envelope.data, req.field_path)
    data_copy = copy.deepcopy(envelope.data)
    data_copy, ok = set_field_by_path(data_copy, req.field_path, req.new_value)
    if not ok:
        raise HardValidationFailed(f"无法在文档结构中定位路径: {req.field_path}")

    # Layer 1 校验：用户手动清空草稿字段不阻断保存
    l1_issues = run_layer1_validation(doc_type, data_copy, is_patch=True)
    if l1_issues:
        raise HardValidationFailed(f"修改导致结构校验失败: {l1_issues[0].issue}")

    envelope.data = data_copy

    # 更新 field_sources: 若非 user_input，则置为 user_edited
    if envelope.field_sources.get(req.field_path) != "user_input":
        envelope.field_sources[req.field_path] = "user_edited"

    # 清空失效的 audit_cache
    envelope.audit_cache = None

    saved = await save_envelope(session, envelope)

    # 实体更名提示扫描
    reference_hints: list[dict[str, str]] = []
    if req.field_path.endswith(".name") and isinstance(old_val, str) and old_val.strip():
        old_name = old_val.strip()
        doc_str = json.dumps(saved.data, ensure_ascii=False)
        if old_name in doc_str:
            reference_hints.append({
                "field_path": req.field_path,
                "snippet": f"检测到文档其余部分可能存在旧名称 '{old_name}' 的引用，请按需手动核对。"
            })

    return saved, reference_hints


# ---------------------------------------------------------------------------
# AI Field Revision & Cascade Suggestion (Prompt A)
# ---------------------------------------------------------------------------

PROMPT_A_SYSTEM = """你是商业网络小说系统的设定精修助手（Field Revision & Cascade Assistant）。

## 任务
根据用户的修改意见，精准重写目标字段（target_field_path），并扫描当前文档其余字段，识别因本次修改而产生明显逻辑冲突或人设割裂的关联字段。

## 核心原则
1. 忠实用户意图与字段类型：proposed_value 必须严格落实修改意见、符合原字段数据类型与篇幅，全部使用纯简体中文。
2. 因果一致：重写必须与文档里**其余未修改的字段**保持因果自洽。用户改了主角身份，就得让 core_payoffs / central_conflict 里对新身份的依赖说得通；不能一边改身份、一边留着旧身份的动机与回报。
3. 最小化改动：只重写目标字段。其余字段一个都不许顺手重写，确实被这次修改推翻的，只能作为 cascade_suggestions 列出来，由作者逐条勾选。
4. 严守上游权威事实与静动态边界：不得违背原始创意与用户约束，不得在静态档案中剧透开篇后才会发生的剧情事件。
5. 严守保护权限：
   - 若受影响字段在 protected_paths 中：只能提示冲突警告，必须设 conflict_only=true 且 proposed_value=null，严禁产出替代文本。
   - 若受影响字段在 user_edited_paths 中：允许给出建议值，但必须设 is_user_edited=true 提醒用户谨慎勾选。
6. 只输出合法 JSON 对象，禁止 Markdown 围栏或解释。

## 输出字段规范
{
  "proposed_value": "与目标字段原类型一致的新值",
  "revision_note": "20字以内，说明本次修订要点",
  "cascade_suggestions": [
    {
      "field_path": "受影响的完整路径（对象数组必须用语义ID，如 characters.char_protagonist.speech_style）",
      "conflict_only": false,
      "is_user_edited": false,
      "proposed_value": "与该字段原类型一致的建议值；当 conflict_only=true 时必须为 null",
      "reason": "30字以内，说明不改会导致何种前后矛盾"
    }
  ]
}
"""


async def ai_revise_field(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    req: AiReviseRequest,
) -> RevisionPreview:
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.working_version != req.expected_working_version:
        raise Conflict("版本号已过时，请刷新后重试")

    envelope = await get_working_envelope(session, project_id, doc_type)

    if is_protected_field(req.field_path, envelope.field_sources):
        raise Forbidden("该字段属于作者原文事实，严禁 AI 重新生成或改写！")

    # 查询项目原始创意与约束
    proj_row = await fetch_one(
        session,
        "SELECT seed_idea, setup_state FROM projects WHERE id = :id",
        id=project_id,
    )
    original_idea = proj_row["seed_idea"] if proj_row else ""
    setup_state = (
        proj_row["setup_state"]
        if proj_row and isinstance(proj_row["setup_state"], dict)
        else {}
    )
    user_constraints = setup_state.get("user_constraints", [])

    user_input_paths = protected_paths(envelope.field_sources)
    user_edited_paths = [p for p, s in envelope.field_sources.items() if s == "user_edited"]
    current_val = get_field_by_path(envelope.data, req.field_path)

    user_prompt = f"""## 上游权威基准（严禁违背）
- 原始创意：{original_idea}
- 用户约束：{json_dumps(user_constraints)}

## 当前完整文档（{doc_type} 纯值）
{json_dumps(envelope.data)}

## 受保护字段路径
- 原文事实（严禁产出替代值，仅可报 conflict_only）：{json_dumps(user_input_paths)}
- 用户已定稿（仅作提醒，默认不自动覆写）：{json_dumps(user_edited_paths)}

## 本次修改指令
- 目标字段路径：{req.field_path}
- 当前值：{json_dumps(current_val)}
- 用户修改意见：{req.user_instruction}

请输出修订预览与关联建议 JSON。"""

    res = await model_gateway.chat_completion(
        node="field_revision",
        task_name=f"字段定向修订 ({req.field_path})",
        messages=[
            {"role": "system", "content": PROMPT_A_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        temperature=0.3,
        json_mode=True,
    )

    try:
        content_dict = json.loads(res.content) if isinstance(res.content, str) else res.content
    except Exception:
        content_dict = {"proposed_value": req.user_instruction, "revision_note": "AI调整建议", "cascade_suggestions": []}

    # 服务端二次清洗：严格保护 user_input
    sanitized_cascades: list[CascadeSuggestion] = []
    for item in content_dict.get("cascade_suggestions", []):
        fpath = item.get("field_path", "")
        if fpath in user_input_paths:
            sanitized_cascades.append(
                CascadeSuggestion(
                    field_path=fpath,
                    conflict_only=True,
                    is_user_edited=False,
                    proposed_value=None,
                    reason=item.get("reason", "影响核心原文事实，需手动确认"),
                )
            )
        else:
            sanitized_cascades.append(
                CascadeSuggestion(
                    field_path=fpath,
                    conflict_only=bool(item.get("conflict_only", False)),
                    is_user_edited=(fpath in user_edited_paths),
                    proposed_value=item.get("proposed_value"),
                    reason=item.get("reason", ""),
                )
            )

    preview_id = f"rev_{uuid.uuid4().hex[:12]}"
    content_hash = compute_content_hash(envelope.data)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)

    preview = RevisionPreview(
        preview_id=preview_id,
        project_id=project_id,
        doc_type=doc_type,
        base_working_version=envelope.version,
        base_content_hash=content_hash,
        target_field_path=req.field_path,
        proposed_value=content_dict.get("proposed_value"),
        revision_note=content_dict.get("revision_note", ""),
        cascade_suggestions=sanitized_cascades,
        expires_at=expires_at,
    )

    await session.execute(
        text(
            """
            INSERT INTO revision_previews (
                preview_id, project_id, doc_type, base_working_version,
                base_content_hash, target_field_path, proposed_value,
                revision_note, cascade_suggestions, expires_at
            ) VALUES (
                :preview_id, :project_id, :doc_type, :base_working_version,
                :base_content_hash, :target_field_path, CAST(:proposed_value AS jsonb),
                :revision_note, CAST(:cascade_suggestions AS jsonb), :expires_at
            )
            """
        ),
        {
            "preview_id": preview.preview_id,
            "project_id": preview.project_id,
            "doc_type": preview.doc_type,
            "base_working_version": preview.base_working_version,
            "base_content_hash": preview.base_content_hash,
            "target_field_path": preview.target_field_path,
            "proposed_value": json_dumps(preview.proposed_value),
            "revision_note": preview.revision_note,
            "cascade_suggestions": json_dumps([c.model_dump() for c in preview.cascade_suggestions]),
            "expires_at": preview.expires_at,
        },
    )

    return preview


async def apply_revision(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    req: ApplyRevisionRequest,
) -> DocumentVersionEnvelope:
    row = await fetch_one(
        session,
        """
        SELECT preview_id, project_id, doc_type, base_working_version,
               base_content_hash, target_field_path, proposed_value,
               cascade_suggestions, expires_at
        FROM revision_previews
        WHERE preview_id = :pid
        """,
        pid=req.preview_id,
    )
    if not row:
        raise NotFound("修订预览不存在或已失效")

    expires_at = row["expires_at"]
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at)
        except Exception:
            pass
    if isinstance(expires_at, datetime):
        now_utc = datetime.now(timezone.utc)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < now_utc:
            raise Conflict("修订预览已过期，请重新发起 AI 修订")

    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.working_version != req.expected_working_version:
        raise Conflict("当前工作版本已更新，无法应用旧预览")

    envelope = await get_working_envelope(session, project_id, doc_type)
    current_hash = compute_content_hash(envelope.data)
    if current_hash != row["base_content_hash"]:
        raise Conflict("文档在此期间已被修改，请重新获取修订建议")

    # 目标字段不能是受保护字段（作者亲手改过，或按定义属于作者）
    if is_protected_field(row["target_field_path"], envelope.field_sources):
        raise Forbidden("禁止修改原文核心事实字段")

    # 确定主字段值
    main_val = (
        req.target_override_value
        if req.target_override_value is not None
        else row["proposed_value"]
    )
    if isinstance(main_val, str) and (main_val.strip().startswith("[") or main_val.strip().startswith("{")):
        try:
            main_val = json.loads(main_val)
        except Exception:
            pass

    # 校验级联更新
    raw_cascades = row["cascade_suggestions"] or []
    valid_cascades = {
        c["field_path"]: c["proposed_value"]
        for c in raw_cascades
        if isinstance(c, dict) and not c.get("conflict_only")
    }

    for path in req.accepted_cascade_paths:
        if path not in valid_cascades:
            raise HardValidationFailed(f"级联字段 '{path}' 不在合法建议范围内")
        if is_protected_field(path, envelope.field_sources):
            raise Forbidden(f"级联字段 '{path}' 受保护，不可自动覆写")

    # 若当前为 confirmed，fork 新草稿
    if pointer.confirmed_version is not None and pointer.working_version == pointer.confirmed_version:
        new_version = pointer.confirmed_version + 1
        envelope = DocumentVersionEnvelope(
            project_id=project_id,
            doc_type=doc_type,
            version=new_version,
            lifecycle_status="draft",
            data=copy.deepcopy(envelope.data),
            field_sources=copy.deepcopy(envelope.field_sources),
            dependencies=copy.deepcopy(envelope.dependencies),
            outdated_reason=None,
        )
        await session.execute(
            text(
                """
                UPDATE project_doc_pointers
                SET working_version = :new_version, updated_at = NOW()
                WHERE project_id = :project_id AND doc_type = :doc_type
                """
            ),
            {"project_id": project_id, "doc_type": doc_type, "new_version": new_version},
        )
        pointer.working_version = new_version

    data_copy = copy.deepcopy(envelope.data)
    data_copy, _ = set_field_by_path(data_copy, row["target_field_path"], main_val)
    envelope.field_sources[row["target_field_path"]] = "user_edited"

    for path in req.accepted_cascade_paths:
        val = valid_cascades[path]
        data_copy, _ = set_field_by_path(data_copy, path, val)
        envelope.field_sources[path] = "user_edited"

    l1_issues = run_layer1_validation(doc_type, data_copy)
    if l1_issues:
        raise HardValidationFailed(f"应用修改后结构校验失败: {l1_issues[0].issue}")

    envelope.data = data_copy
    envelope.audit_cache = None

    saved = await save_envelope(session, envelope)

    # 作废预览
    await session.execute(
        text("DELETE FROM revision_previews WHERE preview_id = :pid"),
        {"pid": req.preview_id},
    )

    return saved


# ---------------------------------------------------------------------------
# Layer 2 Semantic Audit (Prompt B)
# ---------------------------------------------------------------------------

PROMPT_B_SYSTEM = """你是商业网络小说设定一致性审计专家（Semantic Consistency Auditor）。

## 任务
对照【原始创意】【用户约束】与【已确认上游 Kernel】，审查当前文档是否存在跨阶段违背或页内前后矛盾，并将问题严格区分为【硬冲突(blocking_conflicts)】与【软警告(warnings)】。

## 分级判定标准
1. blocking_conflicts（阻断性硬冲突，必须修复后才能确认）：
   - 篡改或违背原始创意核心事实、事件主体、因果顺序或用户明确约束（例如擅自把原文道具改名、擅自改变能力触发机制）；
   - 静态档案（如 Bible 的角色性格、初始技能、人物关系、世界常识）偷跑了开篇后才会发生的剧情事件或中后期外挂能力；
   - 文档内出现严重逻辑死结（如角色核心定位与关系设定完全矛盾）。
2. warnings（非阻塞警告，提示作者参考，允许忽略）：
   - 性格标签与说话口癖略有脱节、两主角标签轻度重叠、设定表述略模糊等非致命瑕疵。

## 核心原则
1. 宁缺毋滥：若文档忠实原文且内部自洽，blocking_conflicts 与 warnings 均返回 []，passed 设为 true。
2. 尊重用户主权：涉及 user_input_paths 的冲突，`suggested_fix` 只描述「往哪个方向改」，不得把作者原文事实直接替换成另一个版本；优先建议修正非保护字段。
3. `suggested_fix` 是**针对这条问题的具体修改方案**，不是可回填字段的值：
   - 写清改哪一处、保留什么、换成什么方向（如「保留主角的圆框眼镜，把配角改成短发与左眉疤」）；
   - 一条问题牵连多个字段时，就在同一段里分别说明，不要硬凑一个单字段的值；
   - 无法给出具体方案时填 null，不要写空话。
4. 只输出合法 JSON 对象，纯简体中文，禁止 Markdown 围栏或解释。
   字符串内部不要使用英文双引号（"）：需要引述原文或术语时用「」。裸引号会被 JSON 语法当成字符串结束，`issue` 会只剩半句。

（这里刻意不再写"思考收敛指令"：那类段落本身就在提示模型"先想一大堆再收敛"，
在小参数模型上反而把预算烧在思考里。思考在网关层关——`no_think=True` 下发
`chat_template_kwargs.enable_thinking=false`；模型不认这个开关时才靠 max_tokens 兜。）

## 输出字段规范
{
  "passed": true,
  "blocking_conflicts": [
    {
      "field_path": "问题字段路径（使用语义ID）",
      "issue": "一句话说明违背了哪条原始事实或内部逻辑",
      "suggested_fix": "针对这条问题的具体修改方案（自然语言，可涉及多个字段）；无明确方案时填 null"
    }
  ],
  "warnings": [
    {
      "field_path": "问题字段路径（使用语义ID）",
      "issue": "一句话说明轻微瑕疵",
      "suggested_fix": "同上：针对这条问题的具体修改方向；无明确方案时填 null"
    }
  ]
}
"""


def _parse_field_paths(item: dict[str, Any]) -> list[str]:
    """把 LLM 返回的 field_paths（数组）或旧的 field_path（字符串）收敛成数组。"""
    paths = item.get("field_paths")
    if isinstance(paths, list):
        return [str(p).strip() for p in paths if str(p).strip()]
    # 兼容旧格式：字符串，可能用「与」「/」等分隔多个路径
    raw = str(item.get("field_path") or "").strip()
    if not raw:
        return []
    import re
    return [p.strip() for p in re.split(r"\s*[/／、；;与]\s*", raw) if p.strip()]


async def _bible_phase(
    session: AsyncSession, project_id: str, doc_type: DocType, version: int
) -> str | None:
    """Bible 当前处于骨架还是已扩写；其它文档没有阶段之分。

    判据是**内容**（`bible_spec.phase_of_aggregate`），不是 `module_status`：
    后者在 `save_envelope(replace=True)` 里被无条件写成 `expanded`，信它会把
    骨架当完整稿审。
    """
    if doc_type != "bible":
        return None
    aggregate = await bible_store.get_bible(session, project_id, version)
    return (
        bible_spec.phase_of_aggregate(aggregate)
        if aggregate
        else bible_spec.PHASE_SKELETON
    )


def report_from_cache(
    envelope: DocumentVersionEnvelope,
    genesis: dict[str, Any] | None = None,
) -> AuditReport | None:
    """把仍与当前内容一致的审计缓存还原成报告；过期或无缓存返回 None。

    页面刷新时前端不能重新跑一次 LLM 审计（一次要几十秒），但审计结论本来就已经
    落在 `audit_cache` 里。内容指纹变了就说明这份结论已经过期，此时宁可清空面板，
    也不能把旧结论当成当前状态展示。

    Genesis 只要已生成就在指纹里（见 `compute_audit_hash`，与阶段无关）：调用方
    必须把当前已确认的 Genesis 传进来，否则会被判成过期、页面上的审计面板凭空
    消失。骨架期无 Genesis 跑出的旧缓存指纹对不上时同样判过期——宁可重审，
    也不能拿一份没对照过 Genesis 的结论冒充当前结论。
    """
    # 已确认的版本不再恢复审计结论：确认动作本身已经回答了这份报告（带
    # `ignore_warnings` 确认 = 明确忽略）。新确认的版本会在 `confirm_document`
    # 里清掉缓存，但历史数据可能还带着旧缓存，所以读侧也按版本状态兜一层。
    if envelope.lifecycle_status == "confirmed":
        return None
    cache = envelope.audit_cache
    if cache is None:
        return None
    # Genesis 只要存在就参与指纹（与缓存产生时的阶段无关）：审计端同口径。
    participates = envelope.doc_type == "bible" and genesis is not None
    content_hash = compute_audit_hash(
        envelope.doc_type, envelope.data, genesis if participates else None
    )
    if cache.content_hash != content_hash:
        return None
    return AuditReport(
        passed=cache.passed,
        blocking_conflicts=cache.blocking_conflicts,
        warnings=cache.warnings,
        cached=True,
        phase=cache.phase,
        content_hash=content_hash,
        audited_at=cache.audited_at,
    )


async def audit_document(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    *,
    force: bool = False,
) -> AuditReport:
    """审计当前工作版本文档。

    `force=True` 跳过缓存，真的重跑一次。作者点「运行语义审计」时应该走这条路：
    内容没变时缓存会 0ms 返回同一份结论，界面上看起来就是「点了没反应」——
    而作者点这个按钮的意思本来就是「再查一遍」。页面加载/确认流程仍走缓存，
    那些地方不需要为同一份内容再付一次几分钟的模型调用。
    """
    envelope = await get_working_envelope(session, project_id, doc_type)
    # 阶段先定：它决定骨架投影与审计口径（Genesis 是否参与只看它是否已生成）。
    phase: str | None = None
    if doc_type == "bible":
        phase = (
            await _bible_phase(session, project_id, doc_type, envelope.version)
            or bible_spec.PHASE_SKELETON
        )
    # Genesis 只要已经生成就参与审计，与阶段无关：开局包在生成骨架时已同时
    # 生成并冻结它，第 5 步确认时必定在库里——「骨架期还没生成」是旧两段管线的
    # 前提，已不成立。阶段仍决定骨架投影与扩写字段降级（见下方）。作者在第 4/5
    # 步改了骨架字段又没重推 Genesis，审计报出矛盾正是期望行为（或回第 4 步重推）。
    genesis_document = (
        await genesis_service.get_genesis(session, project_id)
        if doc_type == "bible"
        else None
    )
    # 缓存指纹必须覆盖本次真正的审计输入，否则 Genesis 重推后圣经原文没动，
    # 旧的「通过」会被当成当前结论。
    content_hash = compute_audit_hash(doc_type, envelope.data, genesis_document)

    # 缓存命中 0ms
    if not force and envelope.audit_cache and envelope.audit_cache.content_hash == content_hash:
        return AuditReport(
            passed=envelope.audit_cache.passed,
            blocking_conflicts=envelope.audit_cache.blocking_conflicts,
            warnings=envelope.audit_cache.warnings,
            cached=True,
            phase=envelope.audit_cache.phase or phase,
            content_hash=content_hash,
            audited_at=envelope.audit_cache.audited_at,
        )

    # Layer 1
    l1_issues = run_layer1_validation(doc_type, envelope.data)
    blocking: list[AuditIssue] = list(l1_issues)
    warnings: list[AuditIssue] = []

    # Layer 2 LLM
    proj_row = await fetch_one(
        session,
        "SELECT seed_idea, genre_primary, platform_id, pov_mode, story_scale, "
        "word_count_target, chapter_word_target, opening_style, setup_state "
        "FROM projects WHERE id = :id",
        id=project_id,
    )
    proj_row = proj_row or {}
    original_idea = proj_row.get("seed_idea") or ""
    setup_state = proj_row.get("setup_state")
    setup_state = setup_state if isinstance(setup_state, dict) else {}
    drafts = setup_state.get("drafts") if isinstance(setup_state.get("drafts"), dict) else {}
    user_constraints = setup_state.get("user_constraints", [])

    if doc_type == "kernel":
        # Kernel 有自己的审计口径：二十来行字的文档，病灶是「基调被加重 / 局部改了
        # 忘了同步 / 机制只有代价」。喂它 Bible 的清单只会让模型把注意力分给不存在的
        # 字段。控制参数也从项目本身补齐——没有「用户要轻松」这个前提，就无从判断
        # 「沉重」是不是违背意图。
        system_prompt = kernel_audit.KERNEL_AUDIT_SYSTEM
        user_prompt = kernel_audit.build_kernel_audit_user_prompt(
            raw_idea=original_idea,
            constraints=_first_text(drafts.get("constraints"), user_constraints),
            selected_genre=_first_text(drafts.get("genre_primary"), proj_row.get("genre_primary")),
            tone_tags=drafts.get("tone_tags"),
            avoid_tags=drafts.get("avoid_tags"),
            platform_id=_first_text(drafts.get("platform_id"), proj_row.get("platform_id")),
            volume_tier=_first_text(drafts.get("story_scale"), proj_row.get("story_scale")),
            target_total_words=drafts.get("word_count_target") or proj_row.get("word_count_target"),
            target_chapter_words=drafts.get("chapter_word_target") or proj_row.get("chapter_word_target"),
            pov_mode=_first_text(drafts.get("pov_mode"), proj_row.get("pov_mode")),
            opening_preference=_first_text(drafts.get("opening_style"), proj_row.get("opening_style")),
            kernel=envelope.data,
        )
    else:
        confirmed_kernel_json = None
        confirmed_kernel_dict: dict[str, Any] = {}
        k_ptr = await get_or_create_pointer(session, project_id, "kernel")
        if k_ptr.confirmed_version:
            k_env = await get_envelope_version(session, project_id, "kernel", k_ptr.confirmed_version)
            if k_env:
                confirmed_kernel_dict = k_env.data if isinstance(k_env.data, dict) else {}
                confirmed_kernel_json = json_dumps(k_env.data)

        if doc_type == "bible":
            # Bible 用专用审计口径：旧 PROMPT_B_SYSTEM 把 Genesis/Architecture 的
            # 病灶混在一起，还要求模型看一份对 Bible 并不存在的「受保护字段路径」。
            #
            # 阶段已在函数入口定好：骨架期的扩写字段本来就该是空的，不声明阶段，
            # 模型会把它们全报成 blocking（实测 8~9 条），作者被卡在闸门前。
            system_prompt = bible_audit.build_bible_audit_system(phase)
            # 审计只该看到这一阶段真实存在的数据。骨架期把整份旧形状文档塞给
            # 模型时，里面会带上几十个尚未生成的空扩写字段（还有以前从
            # core_premise 镜像出来的副本），模型就会对着空字段编问题。
            # `skeleton_only` 与 Genesis 共用同一张骨架白名单，输入 = 生成要求。
            bible_payload = (
                bible_spec.skeleton_only(envelope.data)
                if phase == bible_spec.PHASE_SKELETON
                else envelope.data
            )
            # Genesis 是开篇那一刻的 L0 事实，开局包生成骨架时已一并冻结，骨架期
            # 同样拿它对照。入口处已取好（缓存指纹也依赖它），这里直接复用，
            # 避免同一次审计查两遍。
            user_prompt = bible_audit.build_bible_audit_user_prompt(
                raw_idea=original_idea,
                constraints=_first_text(drafts.get("constraints"), user_constraints),
                kernel=confirmed_kernel_dict,
                genesis=genesis_document,
                bible=bible_payload,
                phase=phase,
            )
        else:
            system_prompt = PROMPT_B_SYSTEM
            # 非内核文档动辄上千行，展开成多行会把提示词撑爆；只有 Kernel 需要
            # 「一行都别看漏」的排版（见 kernel_audit.build_kernel_audit_user_prompt）。
            user_prompt = f"""## 上游权威依据
- 原始创意：{original_idea}
- 用户约束：{json_dumps(user_constraints)}
- 已确认 Kernel：{confirmed_kernel_json or "暂无或当前即为内核"}

## 当前待审计文档（{doc_type}）
{json_dumps(envelope.data)}

## 受保护字段路径（作者原文事实：只描述修改方向，不要替作者改定稿）
{json_dumps(protected_paths(envelope.field_sources))}

请输出语义一致性审计 JSON。"""

    res = await model_gateway.chat_completion(
        node="document_audit",
        task_name=f"文档一致性审计 ({doc_type})",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        temperature=0.2,
        # 纯比对判错任务，不需要思维链。网关会下发
        # `chat_template_kwargs.enable_thinking=false` / `enable_thinking=false` /
        # `thinking_budget=0`（等价于 SDK 的 extra_body）。
        # 注意：是否真生效取决于模型的 chat template——Inkling 系不认这个开关，
        # Qwen3.8 认（实测 0 reasoning token）。
        no_think=True,
        response_format={"type": "json_object"},
    )

    try:
        report_dict = json.loads(res.content) if isinstance(res.content, str) else res.content
    except Exception:
        report_dict = {"passed": len(blocking) == 0, "blocking_conflicts": [], "warnings": []}

    llm_blocking: list[AuditIssue] = []
    llm_warnings: list[AuditIssue] = []
    for b in report_dict.get("blocking_conflicts", []):
        llm_blocking.append(
            AuditIssue(
                field_paths=_parse_field_paths(b),
                issue=b.get("issue", ""),
                suggested_fix=b.get("suggested_fix"),
            )
        )
    for w in report_dict.get("warnings", []):
        llm_warnings.append(
            AuditIssue(
                field_paths=_parse_field_paths(w),
                issue=w.get("issue", ""),
                suggested_fix=w.get("suggested_fix"),
            )
        )

    if doc_type == "bible" and phase == bible_spec.PHASE_SKELETON:
        # 提示词说了不算数：模型照样会把空的扩写字段报成 blocking。这里按字段集
        # 硬性降级——只落在扩写字段上的条目，在骨架期不可能是骨架缺陷。
        llm_blocking, downgraded = bible_audit.split_expansion_blockers(
            llm_blocking, phase
        )
        llm_warnings.extend(downgraded)

    blocking.extend(llm_blocking)
    warnings.extend(llm_warnings)

    passed = len(blocking) == 0

    cache_record = AuditCacheRecord(
        content_hash=content_hash,
        passed=passed,
        blocking_conflicts=blocking,
        warnings=warnings,
        phase=phase,
    )
    envelope.audit_cache = cache_record
    await save_envelope(session, envelope)

    return AuditReport(
        passed=passed,
        blocking_conflicts=blocking,
        warnings=warnings,
        cached=False,
        phase=phase,
        content_hash=content_hash,
        audited_at=cache_record.audited_at,
    )


# ---------------------------------------------------------------------------
# Confirm & Outdated Propagation
# ---------------------------------------------------------------------------

async def audit_is_current(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> bool:
    """当前内容是否已经有一份**通过且没过期**的审计。

    「审过」和「现在还是这份内容」是两件事：作者审完之后又改了一个字段，
    旧的 passed 就作废了。判据是缓存里的内容指纹与当前内容是否一致——这也是
    `audit_document` 的缓存键，两处必须同一把尺子。
    """
    envelope = await get_working_envelope(session, project_id, doc_type)
    cache = envelope.audit_cache
    if cache is None or not cache.passed:
        return False
    # 与 `audit_document` 同口径：Genesis 存在即参与指纹，与缓存的阶段无关。
    genesis_document = (
        await genesis_service.get_genesis(session, project_id)
        if doc_type == "bible"
        else None
    )
    return cache.content_hash == compute_audit_hash(
        doc_type, envelope.data, genesis_document
    )


async def confirm_document(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    req: ConfirmDocRequest,
) -> DocumentVersionEnvelope:
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.working_version != req.expected_working_version:
        raise Conflict("版本号已过时，请刷新后重试确认")

    # 执行审计
    report = await audit_document(session, project_id, doc_type)
    if report.blocking_conflicts:
        raise HardValidationFailed(
            f"存在阻断性硬冲突，必须修复后才能确认: {report.blocking_conflicts[0].issue}"
        )

    if report.warnings and not req.ignore_warnings:
        raise Conflict("存在未处理的审计警告，请确认是否忽略")

    envelope = await get_working_envelope(session, project_id, doc_type)
    envelope.lifecycle_status = "confirmed"
    envelope.outdated_reason = None
    # 确认即接受这份审计结论：缓存随确认一起清掉。
    #
    # 留着它，页面刷新时 `report_from_cache` 会认为「当前内容仍然有一份有效的
    # 警告」，于是一份已经确认生效的版本继续顶着「建议微调」的黄条。确认动作
    # 本身就是作者对警告的回答（带 `ignore_warnings` 确认 = 明确忽略），结论
    # 已经消费掉了；下次再审计会重新跑一遍，而不是复用这份旧结论。
    envelope.audit_cache = None
    saved = await save_envelope(session, envelope)

    new_confirmed_version = envelope.version
    await session.execute(
        text(
            """
            UPDATE project_doc_pointers
            SET confirmed_version = :ver, updated_at = NOW()
            WHERE project_id = :project_id AND doc_type = :doc_type
            """
        ),
        {
            "project_id": project_id,
            "doc_type": doc_type,
            "ver": new_confirmed_version,
        },
    )

    # 沿 DOC_DEPENDENCY_GRAPH 标记下游为 outdated
    downstreams = [
        d for d, upstreams in DOC_DEPENDENCY_GRAPH.items() if doc_type in upstreams
    ]
    for d in downstreams:
        d_ptr = await get_or_create_pointer(session, project_id, d)
        if d_ptr.confirmed_version:
            d_env = await get_envelope_version(session, project_id, d, d_ptr.confirmed_version)
            if d_env and d_env.dependencies.get(doc_type) != new_confirmed_version:
                d_env.lifecycle_status = "outdated"
                d_env.outdated_reason = f"上游 {doc_type} 已更新至 v{new_confirmed_version}（当前基于 v{d_env.dependencies.get(doc_type, 1)}）"
                await save_envelope(session, d_env)

    return saved


# ---------------------------------------------------------------------------
# Discard Draft
# ---------------------------------------------------------------------------

async def discard_draft(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> DocumentVersionEnvelope:
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.confirmed_version is None or pointer.working_version == pointer.confirmed_version:
        raise Conflict("当前没有可放弃的草稿版本")

    # 删除未确认的工作版本
    if doc_type == "bible":
        await bible_store.delete_version(session, project_id, pointer.working_version)
    else:
        await session.execute(
            text(
                """
                DELETE FROM project_document_versions
                WHERE project_id = :project_id AND doc_type = :doc_type AND version = :ver
                """
            ),
            {
                "project_id": project_id,
                "doc_type": doc_type,
                "ver": pointer.working_version,
            },
        )

    # 回退工作指针
    await session.execute(
        text(
            """
            UPDATE project_doc_pointers
            SET working_version = :conf_ver, updated_at = NOW()
            WHERE project_id = :project_id AND doc_type = :doc_type
            """
        ),
        {
            "project_id": project_id,
            "doc_type": doc_type,
            "conf_ver": pointer.confirmed_version,
        },
    )

    confirmed = await get_envelope_version(
        session, project_id, doc_type, pointer.confirmed_version
    )
    if not confirmed:
        raise NotFound("回退的目标已确认版本不存在")
    return confirmed


# ---------------------------------------------------------------------------
# Deferred Decision AI Proposal (Item 7)
# ---------------------------------------------------------------------------

PROMPT_DECISION_SYSTEM = """你是商业网络小说的决策架构师。
任务：针对待决设计项（如书名、核心动机、高潮解题方向、结局倾向、核心悬念未决项等），结合已确认故事上下文生成 3~5 个具有强烈商业网文吸引力、逻辑自洽的决策候选卡片。
每个卡片必须包含：
- option_id: 唯一ID（如 opt_1）
- title: 方案标题（如“孤注一掷逆转流”）
- description: 方案具体内容
- rationale: 推荐理由（为什么适合当前题材与人设）
- patch_field_path: 建议回写的字段路径（如 "story_identity.title" 或 "protagonist_core.core_motivation"）
- patch_value: 回写的纯值内容
仅输出合法 JSON 对象 {"decision_key": "...", "options": [...]}。
"""


async def propose_decisions(
    session: AsyncSession,
    project_id: str,
    req: Any,
) -> Any:
    from app.schemas.document_envelope import (
        DecisionOption,
        DecisionProposeResponse,
    )

    row = await fetch_one(
        session,
        "SELECT seed_idea, setup_state FROM projects WHERE id = :pid",
        pid=project_id,
    )
    seed = (row or {}).get("seed_idea") or ""
    setup = (row or {}).get("setup_state") or {}
    drafts = setup.get("drafts") or {} if isinstance(setup, dict) else {}
    kernel_data = drafts.get("kernel") or {}

    user_text = f"""## 故事背景
- 原始创意：{seed}
- 核心内核：{json_dumps(kernel_data)}
- 待决项类型：{req.decision_key}
- 具体问题或补充说明：{req.question or req.context_extra or "请根据故事上下文提供最佳候选设计方案"}
- 期望候选数量：{req.count}
"""

    res = await model_gateway.chat_completion(
        node="decision_propose",
        task_name=f"延迟待决项决策提案 ({req.decision_key})",
        messages=[
            {"role": "system", "content": PROMPT_DECISION_SYSTEM},
            {"role": "user", "content": user_text},
        ],
        session=session,
        temperature=0.7,
        json_mode=True,
    )

    try:
        content_dict = json.loads(res.content) if isinstance(res.content, str) else res.content
    except Exception:
        content_dict = {"options": []}

    raw_options = content_dict.get("options") or []
    options = []
    for idx, opt in enumerate(raw_options):
        if isinstance(opt, dict):
            options.append(
                DecisionOption(
                    option_id=opt.get("option_id") or f"opt_{idx + 1}",
                    title=opt.get("title") or f"方案 {idx + 1}",
                    description=opt.get("description") or "",
                    rationale=opt.get("rationale") or "",
                    patch_field_path=opt.get("patch_field_path") or req.decision_key,
                    patch_value=opt.get("patch_value") or opt.get("description") or "",
                )
            )

    return DecisionProposeResponse(
        decision_key=req.decision_key,
        options=options,
    )
