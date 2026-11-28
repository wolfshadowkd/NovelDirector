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
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.document_envelope")

DOC_DEPENDENCY_GRAPH: dict[DocType, list[DocType]] = {
    "kernel": [],
    "bible": ["kernel"],
    "opening_anchor": ["kernel", "bible"],
    "genesis": ["kernel", "bible", "opening_anchor"],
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
        if nxt is _MISSING:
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


async def get_working_envelope(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> DocumentVersionEnvelope:
    pointer = await get_or_create_pointer(session, project_id, doc_type)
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
        await save_envelope(session, envelope)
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
    session: AsyncSession, envelope: DocumentVersionEnvelope
) -> DocumentVersionEnvelope:
    if isinstance(envelope.data, dict) and "lifecycle_status" in envelope.data:
        envelope.data = {k: v for k, v in envelope.data.items() if k != "lifecycle_status"}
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

def compute_initial_field_sources(
    doc_type: DocType, data: dict[str, Any], user_supplements: list[str] | None = None
) -> dict[str, str]:
    sources: dict[str, str] = {}
    if doc_type == "kernel":
        boundaries = data.get("creative_boundaries") or {}
        if boundaries.get("must_preserve"):
            sources["creative_boundaries.must_preserve"] = "user_input"
        if boundaries.get("must_avoid"):
            sources["creative_boundaries.must_avoid"] = "user_input"
    elif doc_type == "bible" and user_supplements:
        for supp in user_supplements:
            sources[supp] = "user_input"
    return sources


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
    return await save_envelope(session, envelope)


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
    return await save_envelope(session, envelope)


# ---------------------------------------------------------------------------
# Layer 1 Deterministic Validation
# ---------------------------------------------------------------------------

def run_layer1_validation(doc_type: DocType, data: dict[str, Any], is_patch: bool = False) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    if doc_type == "kernel":
        # 用户在草稿阶段手动清空字段允许保存；仅在最终审计与确认时校验核心必填
        if not is_patch:
            if not data.get("story_premise"):
                issues.append(AuditIssue(field_path="story_premise", issue="故事核心前提不能为空"))
            protagonist = data.get("protagonist_core") or {}
            if not protagonist.get("primary_goal"):
                issues.append(AuditIssue(field_path="protagonist_core.primary_goal", issue="主角贯穿全书的核心行动目标不可为空"))
    elif doc_type == "bible":
        chars = data.get("characters") or []
        char_ids = {c.get("character_id") for c in chars if isinstance(c, dict) and c.get("character_id")}
        rels = data.get("relationships") or []
        for idx, r in enumerate(rels):
            if isinstance(r, dict):
                pa = r.get("party_a_id")
                pb = r.get("party_b_id")
                cids = r.get("character_ids") or []
                check_ids = cids if cids else ([pa, pb] if pa and pb else [])
                for cid in check_ids:
                    if cid and cid not in char_ids:
                        issues.append(
                            AuditIssue(
                                field_path=f"relationships.{r.get('relationship_id', f'rel_{idx}')}",
                                issue=f"人物关系引用的角色ID '{cid}' 不存在于角色档案列表中",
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
2. 严守上游权威事实与静动态边界：不得违背原始创意与用户约束，不得在静态档案中剧透开篇后才会发生的剧情事件。
3. 最小化联动：cascade_suggestions 只列出【确实产生明显矛盾】的关联字段（最多 3 条；无矛盾返回 []）。
4. 严守保护权限：
   - 若受影响字段在 user_input_paths 中：只能提示冲突警告，必须设 conflict_only=true 且 proposed_value=null，严禁产出替代文本。
   - 若受影响字段在 user_edited_paths 中：允许给出建议值，但必须设 is_user_edited=true 提醒用户谨慎勾选。
5. 只输出合法 JSON 对象，禁止 Markdown 围栏或解释。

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

    if envelope.field_sources.get(req.field_path) == "user_input":
        raise Forbidden("该字段属于用户原文事实 (user_input)，严禁 AI 重新生成或改写！")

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

    user_input_paths = [p for p, s in envelope.field_sources.items() if s == "user_input"]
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

    # 确认目标字段非 user_input
    if envelope.field_sources.get(row["target_field_path"]) == "user_input":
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
        if envelope.field_sources.get(path) == "user_input":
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
2. 尊重用户主权：涉及 user_input_paths 的冲突，suggested_value 必须为 null（引导作者手动决策），优先建议修正非保护字段。
3. 只输出合法 JSON 对象，纯简体中文，禁止 Markdown 围栏或解释。
4. 思考收敛硬约束（Thinking Directive）：
   - 快速比对核心：优先排查核心事实、硬性设定违背或静态偷跑，严禁大段复述输入文档。
   - 拒绝细枝末节过度思考：若无明显硬冲突，立即收敛并判定 passed: true，严禁在微小语义上无限发散或循环纠结。
   - 推理思考过程保持精炼短小，完成比对后立即结束思考输出规范 JSON。

## 输出字段规范
{
  "passed": true,
  "blocking_conflicts": [
    {
      "field_path": "问题字段路径（使用语义ID）",
      "issue": "一句话说明违背了哪条原始事实或内部逻辑",
      "suggested_value": "建议修正值；若涉及 user_input 或需作者决策则为 null"
    }
  ],
  "warnings": [
    {
      "field_path": "问题字段路径（使用语义ID）",
      "issue": "一句话说明轻微瑕疵",
      "suggested_value": "建议修正值或 null"
    }
  ]
}
"""


async def audit_document(
    session: AsyncSession, project_id: str, doc_type: DocType
) -> AuditReport:
    envelope = await get_working_envelope(session, project_id, doc_type)
    content_hash = compute_content_hash(envelope.data)

    # 缓存命中 0ms
    if envelope.audit_cache and envelope.audit_cache.content_hash == content_hash:
        return AuditReport(
            passed=envelope.audit_cache.passed,
            blocking_conflicts=envelope.audit_cache.blocking_conflicts,
            warnings=envelope.audit_cache.warnings,
            cached=True,
        )

    # Layer 1
    l1_issues = run_layer1_validation(doc_type, envelope.data)
    blocking: list[AuditIssue] = list(l1_issues)
    warnings: list[AuditIssue] = []

    # Layer 2 LLM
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

    confirmed_kernel_json = None
    if doc_type != "kernel":
        k_ptr = await get_or_create_pointer(session, project_id, "kernel")
        if k_ptr.confirmed_version:
            k_env = await get_envelope_version(session, project_id, "kernel", k_ptr.confirmed_version)
            if k_env:
                confirmed_kernel_json = json_dumps(k_env.data)

    user_prompt = f"""## 上游权威依据
- 原始创意：{original_idea}
- 用户约束：{json_dumps(user_constraints)}
- 已确认 Kernel：{confirmed_kernel_json or "暂无或当前即为内核"}

## 当前待审计文档（{doc_type}）
{json_dumps(envelope.data)}

## 受保护字段路径
{json_dumps(envelope.field_sources)}

请输出语义一致性审计 JSON。"""

    res = await model_gateway.chat_completion(
        node="document_audit",
        task_name=f"文档一致性审计 ({doc_type})",
        messages=[
            {"role": "system", "content": PROMPT_B_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        temperature=0.2,
        no_think=True,
        response_format={"type": "json_object"},
    )

    try:
        report_dict = json.loads(res.content) if isinstance(res.content, str) else res.content
    except Exception:
        report_dict = {"passed": len(blocking) == 0, "blocking_conflicts": [], "warnings": []}

    for b in report_dict.get("blocking_conflicts", []):
        blocking.append(
            AuditIssue(
                field_path=b.get("field_path", ""),
                issue=b.get("issue", ""),
                suggested_value=b.get("suggested_value"),
            )
        )
    for w in report_dict.get("warnings", []):
        warnings.append(
            AuditIssue(
                field_path=w.get("field_path", ""),
                issue=w.get("issue", ""),
                suggested_value=w.get("suggested_value"),
            )
        )

    passed = len(blocking) == 0

    cache_record = AuditCacheRecord(
        content_hash=content_hash,
        passed=passed,
        blocking_conflicts=blocking,
        warnings=warnings,
    )
    envelope.audit_cache = cache_record
    await save_envelope(session, envelope)

    return AuditReport(
        passed=passed,
        blocking_conflicts=blocking,
        warnings=warnings,
        cached=False,
    )


# ---------------------------------------------------------------------------
# Confirm & Outdated Propagation
# ---------------------------------------------------------------------------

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
