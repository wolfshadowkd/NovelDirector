"""审计问题的定点修复（软警告 + 硬冲突共用一条流水线）。

审计给出的是「哪条设定有问题」，不是「改成什么」。这个模块把两者接起来：
模型只负责**给出编辑清单**（路径 + 新值），引擎负责定位、校验、写入。

软警告与硬冲突走的是同一套机制，区别只在取哪一份问题清单（`scope`）：
硬冲突同样要「模型给值、引擎校验」，只是它阻断确认，作者更需要一键修。

和章节精修（`quality/edits.py`）同一条原则：**没被清单点到的字节一个都不动**。
这不是靠提示词约束模型，而是靠代码——`apply` 只走 `set_field_by_path`，
不在清单里的字段在物理上不可能被改到。

级联（警告之外的连带修改）另有两条硬规矩：

1. 只认**同一个实体内部**的级联。改 `power_systems.sys_01.tier_system[3].tier_name`
   时，`power_systems.sys_01.tiers_or_stages[3]` 可以跟着改；`characters.char_antagonist_01.*`
   不行——那里出现的同名文本多半是**另一个实体本来就叫这个名**（实测里反派墨渊
   的身份就叫「回廊之主」，把层级改名顺手替换过去等于把反派改名了）。
2. 级联只允许「把旧名替换成新名」这一个动作，新值必须等于
   `旧值.replace(旧名, 新名)`。模型不能借级联之名改写别处的文字。

跨实体的同名引用不会被静默丢掉，而是进 `remaining_references` 交给作者判断。
"""

from __future__ import annotations

import copy
import json
import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict
from app.db.session import fetch_one
from app.schemas.document_envelope import (
    AuditIssue,
    AuditReport,
    DocType,
    DocumentVersionEnvelope,
    FixScope,
    WarningFixEdit,
    WarningFixReference,
    WarningFixRequest,
    WarningFixResult,
    WarningFixSkipped,
)
from app.services.audit_heuristics import cosmetic_edit_reason, looks_like_instruction
from app.services.common import json_dumps
from app.services.document_envelope import (
    audit_document,
    expand_field_paths,
    fork_working_draft,
    get_field_by_path,
    get_or_create_pointer,
    get_working_envelope,
    protected_paths,
    resolve_field_slot,
    run_layer1_validation,
    save_envelope,
    set_field_by_path,
)
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.warning_fix")


#: 只有这些字段的改动才会产生「别处还在用旧名字」的问题。
RENAME_SUFFIXES = (".name", ".tier_name", ".title", ".alias", ".designation")

#: `tier_system[n].tier_name` 与 `tiers_or_stages[n]` 是同一份数据的两种写法。
_TIER_MIRROR = re.compile(r"^(?P<prefix>.+?)\.tier_system\[(?P<index>\d+)\]\.tier_name$")
_TIERS_STAGE_ITEM = re.compile(r"^(?P<prefix>.+?)\.tiers_or_stages\[(?P<index>\d+)\]$")
_TIERS_STAGE_ARRAY = re.compile(r"^(?P<prefix>.+?)\.tiers_or_stages$")
_TIER_SYSTEM_ARRAY = re.compile(r"^(?P<prefix>.+?)\.tier_system$")

#: 审计偶尔会把两处问题拼成一条路径（`a.appearance / b.appearance`）。
_PATH_SEP = re.compile(r"\s*[/／、；;]\s*")

#: 一次最多采纳多少条级联，防止模型把整份文档都「级联」一遍。
MAX_CASCADES = 8


SYSTEM_PROMPT = """你是商业网络小说的设定微调编辑。任务是**只针对一致性审计点名的问题**做定点修改，
不改动任何其他设定。

## 铁律
1. 只输出**编辑清单**，不要重写整份文档。一条编辑只改一个字段。
2. `field_path` 必须**逐字复制**审计里给出的那条路径（含 `[3]` 这类下标），
   不要自己改写成别的写法。**同一个字段最多一条 fix；一个问题点名了几个字段，
   就要给几条 fix**——少给一条，这个问题就没修完，复审还会报同一件事。
3. 修「雷同 / 同质化 / 模板化」这类问题时，**必须把重复的具体细节换掉**：
   不能只调换语序、删两个词、或换成近义词。为了让两个角色的视觉/语言锚点不重叠，
   写出新的具体细节（外貌、习惯、道具、口癖）是这次修复的**本职工作**，
   不属于「编造设定」；但也不要顺手改掉与问题无关的字段。
4. **不许把当前值原样交回来**，哪怕理由写「保留原貌」「作为基准」「后续再改」。
   一次修复就要把所有点名的问题改到位，没有「这一步先保留、下一步再改」这回事。
5. `kind="cascade"` 只在**同一个实体内部**、且那处文本逐字引用了你刚改掉的旧名时才允许提交，
   并在 `because` 里写触发它的 fix 路径。同一实体 = 路径前两段相同
   （`power_systems.sys_01.…` 与 `power_systems.sys_01.…`）。
   跨实体的同名引用（尤其是**另一个角色/势力本来就叫这个名字**）**不要改**——改了等于把别人改名。
   不确定就不提交，引擎会把剩下的引用列给作者。
6. `new_value` 必须是**字段的最终值本身**，不是「该怎么改」的说明：
   字符串字段给完整的替换文本（不是 diff、不是说明、不是「请将 A 改为 B」），
   数组给完整数组，对象给完整对象。类型必须与字段原值一致。
7. 不要照抄「审计修改方案」里那句话——它描述的是往哪个方向改，不是可用的设定文本。要写出真正能用的最终值。
8. 不许改动受保护字段（下方清单里的路径，都是作者原文事实）。
9. 真改不动才跳过：写进 `skipped` 并说明原因。**「要区分就得写出新的具体细节」
   不是改不动的理由**——那正是要你做的事。
10. `field_path` 只能是**单个**字段路径，不要用 `/`、`、`、`；` 拼接多个字段。
11. 不要复述文档，不要把整份文档塞进 `new_value`。只给被改字段的新值。
12. `reason` 必须写明**换掉了哪个共享细节、换成了什么**（如「去掉眼镜与手册，
    改为秃顶与烫伤疤」），不要写「优化表述」「保留原貌」这类空话。
13. 只输出 JSON，不要 Markdown 围栏、不要解释。

## 输出
{
  "edits": [
    {"field_path": "逐字复制的审计路径", "kind": "fix", "new_value": "完整替换值",
     "reason": "30 字内说明改了什么", "because": null}
  ],
  "skipped": [
    {"field_path": "审计路径", "reason": "为什么改不了"}
  ]
}
"""

#: scope → （中文名，提示词里的标题）。`all` 先修硬冲突：硬冲突不修完，
#: 确认按钮本来就不给点，先修软警告等于白改一遍。
_SCOPE_LABEL: dict[FixScope, str] = {
    "warnings": "软警告",
    "blocking": "硬冲突",
    "all": "问题",
}


def _select_issues(
    report: AuditReport, scope: FixScope
) -> list[AuditIssue]:
    """本轮要修的问题清单。硬冲突排在前面。"""
    blocking = list(report.blocking_conflicts)
    warnings = list(report.warnings)
    if scope == "blocking":
        return blocking
    if scope == "all":
        return blocking + warnings
    return warnings



def _strip_fence(content: str) -> str:
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _type_ok(old: Any, new: Any) -> bool:
    if isinstance(old, bool) or isinstance(new, bool):
        return isinstance(old, bool) and isinstance(new, bool)
    if isinstance(old, str):
        return isinstance(new, str)
    if isinstance(old, (int, float)):
        return isinstance(new, (int, float))
    if isinstance(old, list):
        return isinstance(new, list)
    if isinstance(old, dict):
        return isinstance(new, dict)
    return old is None


def _same_field(data: Any, path_a: str, path_b: str) -> bool:
    """两条路径是不是同一个槽位。`power_systems[0]` 与 `power_systems.sys_01` 视为相同。"""
    slot_a = resolve_field_slot(data, path_a)
    slot_b = resolve_field_slot(data, path_b)
    if slot_a is None or slot_b is None:
        return path_a.strip() == path_b.strip()
    return slot_a[0] is slot_b[0] and slot_a[1] == slot_b[1] and slot_a[2] == slot_b[2]


def _entity_root(path: str) -> str:
    parts = path.split(".")
    return ".".join(parts[:2]) if len(parts) > 1 else parts[0]


def _is_rename(path: str, old: Any, new: Any) -> bool:
    return (
        isinstance(old, str)
        and isinstance(new, str)
        and path.endswith(RENAME_SUFFIXES)
        and 0 < len(old.strip()) <= 24
        and old.strip() != new.strip()
    )


def _mirror_paths(path: str) -> list[str]:
    """这条字段在文档里有没有「同一份数据的另一种写法」。"""
    m = _TIER_MIRROR.match(path)
    if m:
        return [f"{m.group('prefix')}.tiers_or_stages[{m.group('index')}]"]
    m = _TIERS_STAGE_ITEM.match(path)
    if m:
        return [f"{m.group('prefix')}.tier_system[{m.group('index')}].tier_name"]
    return []


def _mirror_edits(
    data: dict[str, Any], path: str, old_value: Any, new_value: Any
) -> list[tuple[str, Any, Any]]:
    """改完这一处后，同一份数据的另一处该怎么写。

    只在新旧值证明它们原本相同的时候才同步——否则那两处本来就不是同一份数据。
    """
    out: list[tuple[str, Any, Any]] = []
    for mirror in _mirror_paths(path):
        if resolve_field_slot(data, mirror) is None:
            continue
        before = get_field_by_path(data, mirror)
        if before != old_value:
            continue
        out.append((mirror, before, new_value))

    # 警告点在整条 `tier_system` 上：tiers_or_stages 是它的镜像，整体重建
    m = _TIER_SYSTEM_ARRAY.match(path)
    if (
        m
        and isinstance(old_value, list)
        and isinstance(new_value, list)
        and len(old_value) == len(new_value)
    ):
        prefix = m.group("prefix")
        mirror = f"{prefix}.tiers_or_stages"
        old_names = [t.get("tier_name") for t in old_value if isinstance(t, dict)]
        new_names = [t.get("tier_name") for t in new_value if isinstance(t, dict)]
        if (
            resolve_field_slot(data, mirror) is not None
            and get_field_by_path(data, mirror) == old_names
            and old_names != new_names
            and all(isinstance(n, str) and n for n in new_names)
        ):
            out.append((mirror, old_names, new_names))

    # 警告可能点在整条 `tiers_or_stages` 数组上：逐项同步改动过的那几层
    m = _TIERS_STAGE_ARRAY.match(path)
    if (
        m
        and isinstance(old_value, list)
        and isinstance(new_value, list)
        and len(old_value) == len(new_value)
    ):
        prefix = m.group("prefix")
        for index, (before, after) in enumerate(zip(old_value, new_value)):
            if before == after:
                continue
            mirror = f"{prefix}.tier_system[{index}].tier_name"
            if resolve_field_slot(data, mirror) is None:
                continue
            if get_field_by_path(data, mirror) != before:
                continue
            out.append((mirror, before, after))
    return out


def _try_apply(
    data: dict[str, Any], doc_type: DocType, path: str, value: Any
) -> tuple[dict[str, Any] | None, str]:
    """在副本上试写一条修改；写入失败或触发结构校验就整条丢弃。"""
    trial = copy.deepcopy(data)
    trial, ok = set_field_by_path(trial, path, value)
    if not ok:
        return None, "无法写入该路径"
    issues = run_layer1_validation(doc_type, trial, is_patch=True)
    if issues:
        return None, f"修改后结构校验失败：{issues[0].issue}"
    return trial, ""


def _shape_ok(old: Any, new: Any) -> bool:
    """修改不许改变字段的结构：键集合、数组长度必须原样。

    实测里模型拿到整条 `tier_system` 数组后，会把四层的 description 全部重写、
    顺手丢掉 `tier_level`——那已经不是「修这一条警告」了。
    """
    if isinstance(old, dict) and isinstance(new, dict):
        if set(old) != set(new):
            return False
        return all(_shape_ok(old[k], new[k]) for k in old)
    if isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            return False
        return all(_shape_ok(a, b) for a, b in zip(old, new))
    return True


def _narrow(data: dict[str, Any], path: str, issue: str) -> list[str]:
    """警告点在整条数组/对象上时，尽量收窄到「问题真正所在的那一项」。

    警告写的是 `power_systems.sys_01.tier_system`，问题却是「第四层叫回廊之主」。
    不收窄的话模型会把四层全重写一遍——正是作者最怕的那种「顺手改了别处」。
    """
    value = get_field_by_path(data, path)
    if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
        hits: list[str] = []
        for index, item in enumerate(value):
            expanded = expand_field_paths(data, f"{path}[{index}]")
            element = expanded[0] if expanded else f"{path}[{index}]"
            for key, val in item.items():
                if isinstance(val, str) and len(val) >= 2 and val in issue:
                    leaf = f"{element}.{key}"
                    if leaf not in hits:
                        hits.append(leaf)
        return hits
    if isinstance(value, dict):
        return [
            f"{path}.{key}"
            for key, val in value.items()
            if isinstance(val, str) and len(val) >= 2 and val in issue
        ]
    return []


def _warning_fragments(data: dict[str, Any], warning: AuditIssue) -> list[str]:
    """一条警告真正能落地的字段路径。

    审计返回的 field_paths 是数组，每条路径都是有效目标。
    """
    out: list[str] = []
    for raw in (warning.field_paths or []):
        raw = raw.strip()
        if not raw:
            continue
        expanded = expand_field_paths(data, raw)
        if expanded:
            for path in expanded:
                if path not in out:
                    out.append(path)
            continue
        # 路径展开失败时，退回拆分（兼容旧格式）
        for part in _PATH_SEP.split(raw):
            if not part:
                continue
            for path in expand_field_paths(data, part):
                if path not in out:
                    out.append(path)
    return out


def _target_paths(data: dict[str, Any], warning: AuditIssue) -> list[str]:
    """真正允许改的路径：展开 → 收窄。"""
    fragments = _warning_fragments(data, warning)
    narrowed: list[str] = []
    for fragment in fragments:
        for path in _narrow(data, fragment, warning.issue) or [fragment]:
            if path not in narrowed:
                narrowed.append(path)
    return narrowed


def _iter_string_fields(node: Any, path: str = ""):
    """遍历所有字符串叶子，产出 (路径, 文本)。列表元素优先用语义 ID 作为路径段。"""
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _iter_string_fields(value, child)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            sid = None
            if isinstance(item, dict):
                for id_key in (
                    "id",
                    "character_id",
                    "faction_id",
                    "location_id",
                    "item_id",
                    "system_id",
                    "relationship_id",
                    "mystery_id",
                ):
                    candidate = item.get(id_key)
                    if isinstance(candidate, str) and candidate:
                        sid = candidate
                        break
            child = f"{path}.{sid}" if sid else f"{path}[{index}]"
            yield from _iter_string_fields(item, child)
    elif isinstance(node, str):
        yield path, node


def _remaining_references(
    data: dict[str, Any], renamed: list[tuple[str, str]], touched: set[str]
) -> list[WarningFixReference]:
    """改名之后，别处还在用旧名字的位置。只报告，不改。"""
    found: list[WarningFixReference] = []
    for old_name, _new_name in renamed:
        if len(old_name.strip()) < 2:
            continue
        for path, text in _iter_string_fields(data):
            if path in touched or path.endswith((".name", ".tier_name")):
                continue
            if old_name in text:
                found.append(
                    WarningFixReference(field_path=path, snippet=text[:60])
                )
                if len(found) >= 12:
                    return found
    return found


def _build_user_prompt(
    issues: list[AuditIssue],
    data: dict[str, Any],
    protected: list[str],
    original_idea: str,
    user_constraints: Any,
    label: str = "软警告",
) -> str:
    lines: list[str] = [f"## 待修{label}"]
    for index, warning in enumerate(issues, start=1):
        targets = _target_paths(data, warning)
        lines.append(f"{index}. 问题：{warning.issue}")
        lines.append(f"   （审计原文路径：{' '.join(warning.field_paths or [])}）")
        if warning.suggested_fix:
            lines.append(
                "   审计给出的修改方案（**只作方向参考**：它描述的是往哪个方向改，"
                f"不是可以照抄的值）：{warning.suggested_fix}"
            )
        if len(targets) > 1:
            lines.append(
                "   这个问题涉及多个字段，请**分别**提交 fix（每个字段一条，路径不要拼接）："
            )
            for target in targets:
                lines.append(
                    f"     - {target} 当前值：{json_dumps(get_field_by_path(data, target))}"
                )
        elif targets:
            lines.append(f"   要改的字段：{targets[0]}")
            lines.append(f"   当前值：{json_dumps(get_field_by_path(data, targets[0]))}")
        else:
            lines.append("   这个问题定位不到具体字段，请直接写进 skipped。")
        if any(_mirror_paths(t) for t in targets):
            lines.append(
                "   注意：这些字段在文档里各有一份镜像副本，引擎会自动同步，你不用提交它。"
            )
    lines.append("")
    lines.append("## 当前完整文档")
    lines.append(json_dumps(data))
    lines.append("")
    lines.append("## 受保护字段（作者原文事实，禁止修改）")
    lines.append(json_dumps(protected) if protected else "（无）")
    lines.append("")
    lines.append("## 上游权威依据")
    lines.append(f"- 原始创意：{original_idea}")
    lines.append(f"- 用户约束：{json_dumps(user_constraints)}")
    lines.append("")
    lines.append("请输出编辑清单 JSON。")
    return "\n".join(lines)


def _parse_payload(content: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw: Any = content
    if isinstance(raw, str):
        try:
            raw = json.loads(_strip_fence(raw))
        except Exception:
            return [], []
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)], []
    if not isinstance(raw, dict):
        return [], []
    edits = raw.get("edits") or raw.get("fixes") or raw.get("changes") or []
    skipped = raw.get("skipped") or []
    return (
        [x for x in edits if isinstance(x, dict)],
        [x for x in skipped if isinstance(x, dict)],
    )


async def fix_audit_warnings(
    session: AsyncSession,
    project_id: str,
    doc_type: DocType,
    req: WarningFixRequest,
) -> tuple[DocumentVersionEnvelope, WarningFixResult]:
    """一键修掉当前审计点名的问题；`req.scope` 决定修软警告还是硬冲突，改完立刻再审计一次。"""
    pointer = await get_or_create_pointer(session, project_id, doc_type)
    if pointer.working_version != req.expected_working_version:
        raise Conflict(
            f"版本冲突：当前工作版本为 v{pointer.working_version}，"
            f"期望为 v{req.expected_working_version}"
        )

    envelope = await get_working_envelope(session, project_id, doc_type)
    report = await audit_document(session, project_id, doc_type)
    issues = _select_issues(report, req.scope)
    label = _SCOPE_LABEL[req.scope]

    if not issues:
        return envelope, WarningFixResult(
            scope=req.scope,
            warnings_before=[],
            warnings_after=[],
            blocking_after=list(report.blocking_conflicts),
            note=f"当前审计没有{label}，无需修复。",
            audit=report,
        )

    data = copy.deepcopy(envelope.data)
    # 受保护 = 作者亲手改过的字段 + 按定义属于作者的字段（must_preserve）。
    protected = protected_paths(envelope.field_sources)
    # 收窄要在**改之前**算：改完之后旧名已经不在文档里，再收窄就收不到了
    issue_targets = [_target_paths(data, w) for w in issues]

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

    user_prompt = _build_user_prompt(
        issues, data, protected, original_idea, user_constraints, label
    )

    applied: list[WarningFixEdit] = []
    skipped: list[WarningFixSkipped] = []
    feedback: list[str] = []
    raw_skipped: list[dict[str, Any]] = []
    model_error = ""

    for attempt in range(2):
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
        if feedback:
            messages.append(
                {
                    "role": "user",
                    "content": "【重试】上一版没有产生任何可用修改，原因如下，请修正后重新输出完整 JSON：\n- "
                    + "\n- ".join(feedback[:6]),
                }
            )
        try:
            res = await model_gateway.chat_completion(
                node="document_warning_fix",
                task_name=f"{label}一键修复 ({doc_type})",
                messages=messages,
                session=session,
                temperature=0.3,
                max_tokens=4096,
                no_think=True,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001
            # 模型偶尔会把整份文档复述一遍、顶到 32k 被截断。一键修复按钮不该
            # 因此变成一个 500：如实告诉作者"这一轮没改成"，文档保持原样。
            model_error = f"{type(exc).__name__}: {exc}"
            logger.warning("warning_fix: 模型调用失败：%s", model_error)
            break
        raw_edits, raw_skipped = _parse_payload(res.content)

        data, applied, skipped, feedback = _apply_edits(
            data, doc_type, raw_edits, raw_skipped, issues, protected
        )
        if applied:
            break
        logger.info("warning_fix: 第 %s 轮没有可用修改（%s）", attempt + 1, feedback[:2])

    # 模型自己说跳过的，也算进 skipped
    for item in raw_skipped:
        path = str(item.get("field_path") or "").strip()
        if not path or any(s.field_path == path for s in skipped):
            continue
        skipped.append(
            WarningFixSkipped(
                field_path=path, reason=str(item.get("reason") or "模型判定无法修改")
            )
        )

    if not applied:
        note = f"没有产生任何可用的{label}修复，文档保持原样。"
        if model_error:
            note = f"模型这一轮没能返回可用的编辑清单（{model_error[:80]}），文档保持原样，可以稍后重试。"
        return envelope, WarningFixResult(
            applied=[],
            skipped=skipped,
            scope=req.scope,
            warnings_before=issues,
            warnings_after=issues,
            blocking_after=list(report.blocking_conflicts),
            unresolved=[p for w in issues for p in (w.field_paths or [])],
            note=note,
            audit=report,
        )

    # ---- 写入 ----
    envelope = await fork_working_draft(session, project_id, doc_type, pointer, envelope)
    envelope.data = data
    envelope.audit_cache = None
    for edit in applied:
        envelope.field_sources[edit.field_path] = "user_edited"
    saved = await save_envelope(session, envelope)

    # ---- 改完再校审一次 ----
    try:
        after = await audit_document(session, project_id, doc_type)
    except Exception as exc:  # noqa: BLE001
        # 改动已经落库了，复审失败不该把它一起回滚
        logger.warning("warning_fix: 复审失败：%s", exc)
        after = None
    saved = await get_working_envelope(session, project_id, doc_type) or saved
    after_warnings = list(after.warnings) if after else []
    after_blocking = list(after.blocking_conflicts) if after else []

    fixed_paths = {e.field_path for e in applied if e.kind == "fix"}
    unresolved: list[str] = []
    for index, warning in enumerate(issues):
        # 一个问题可能点名多个字段（`a / b`、`characters[*].x`）：**全都改到**才算修完
        fragments = issue_targets[index] or (warning.field_paths or [])
        edited_all = all(
            any(_same_field(data, fragment, p) for p in fixed_paths)
            for fragment in fragments
        )
        # 改过不等于改好：复审还报同一个字段，就得如实说没修掉
        still_flagged = any(
            any(_same_field(data, fragment, w_path) for w in after_warnings for w_path in (w.field_paths or []))
            for fragment in fragments
        )
        if not edited_all or still_flagged:
            unresolved.extend(warning.field_paths or [])

    renamed = [
        (str(e.old_value), str(e.new_value))
        for e in applied
        if e.kind == "fix"
        and isinstance(e.old_value, str)
        and isinstance(e.new_value, str)
        # 只有「改名」才会在别处留下旧名引用；改写一句外貌描写不会
        and _is_rename(e.field_path, e.old_value, e.new_value)
    ]
    remaining = _remaining_references(
        data, renamed, {e.field_path for e in applied}
    )

    fix_count = len([e for e in applied if e.kind == "fix"])
    cascade_count = len([e for e in applied if e.kind == "cascade"])
    note_parts = [f"已修正 {fix_count} 个{label}字段"]
    if cascade_count:
        note_parts.append(f"连带同步 {cascade_count} 处")
    if unresolved:
        note_parts.append(f"{len(unresolved)} 条{label}未修掉")
    if after is None:
        note_parts.append("复审未完成（模型调用失败），请手动点一次「运行语义审计」")
    elif after_warnings:
        same = sum(
            1
            for w in after_warnings
            if any(_same_field(saved.data, w_path, b_path) for w in issues for w_path in (w.field_paths or []) for b in issues for b_path in (b.field_paths or []))
        )
        note_parts.append(f"复审仍有 {len(after_warnings)} 处{label}（{same} 处与修复前相同）")
    else:
        note_parts.append(f"复审已无{label}")
    if after_blocking and req.scope != "blocking":
        note_parts.append(f"⚠ 复审出现 {len(after_blocking)} 处硬冲突，需人工确认")

    return saved, WarningFixResult(
        applied=applied,
        skipped=skipped,
        scope=req.scope,
        warnings_before=issues,
        warnings_after=after_warnings,
        blocking_after=after_blocking,
        unresolved=unresolved,
        remaining_references=remaining,
        note="，".join(note_parts) + "。",
        audit=(
            AuditReport(
                passed=after.passed,
                blocking_conflicts=after_blocking,
                warnings=after_warnings,
                cached=after.cached,
            )
            if after
            else None
        ),
    )


def _apply_edits(
    data: dict[str, Any],
    doc_type: DocType,
    raw_edits: list[dict[str, Any]],
    raw_skipped: list[dict[str, Any]],
    issues: list[AuditIssue],
    protected: list[str],
) -> tuple[dict[str, Any], list[WarningFixEdit], list[WarningFixSkipped], list[str]]:
    """逐条校验并落地，返回（新文档, 采纳的修改, 跳过的修改, 回灌给模型的反馈）。"""
    warn_paths: list[str] = []
    for warning in issues:
        for target in _target_paths(data, warning):
            if target not in warn_paths:
                warn_paths.append(target)
    applied: list[WarningFixEdit] = []
    skipped: list[WarningFixSkipped] = []
    feedback: list[str] = []
    fix_old_by_path: dict[str, tuple[str, str]] = {}

    def reject(path: str, reason: str) -> None:
        skipped.append(WarningFixSkipped(field_path=path, reason=reason))
        feedback.append(f"{path}：{reason}")

    for raw in raw_edits:
        path = str(raw.get("field_path") or "").strip()
        kind = str(raw.get("kind") or "fix").strip().lower()
        new_value = raw.get("new_value", raw.get("value"))
        reason = str(raw.get("reason") or "").strip()

        if not path:
            reject("(空路径)", "缺少 field_path")
            continue
        if kind not in ("fix", "cascade"):
            reject(path, f"未知的 kind：{kind}")
            continue
        if any(_same_field(data, e.field_path, path) for e in applied):
            reject(path, "同一字段重复提交，已忽略")
            continue

        # ---------- 定点修改 ----------
        if kind == "fix":
            target = next((p for p in warn_paths if _same_field(data, p, path)), None)
            if target is None:
                reject(path, "不在本次问题清单里，一键修复只改审计点名的字段")
                continue
            if target in protected or path in protected:
                reject(path, "该字段属于作者原文事实，不允许自动改写")
                continue
            if resolve_field_slot(data, target) is None:
                reject(path, "路径无法在文档中定位")
                continue
            old_value = get_field_by_path(data, target)
            if not _type_ok(old_value, new_value):
                reject(path, f"新值类型（{type(new_value).__name__}）与字段原值（{type(old_value).__name__}）不一致")
                continue
            if not _shape_ok(old_value, new_value):
                reject(path, "修改增删了键或改变了数组长度，只允许改值")
                continue
            if isinstance(new_value, str) and not new_value.strip():
                reject(path, "新值为空")
                continue
            # 模型偶尔会把审计建议那句「请将 A 改为 B」当成 new_value 抄过来。
            # 写进去等于把字段变成一句修改说明，下一轮审计会直接判成硬冲突。
            instruction = looks_like_instruction(new_value)
            if instruction:
                reject(path, instruction)
                continue
            if old_value == new_value:
                reject(path, "与当前值相同，没有实际修改")
                continue
            # 换汤不换药：字节变了，内容没变（调换语序 / 换近义词）。
            # 这种「修改」写进去之后复审照样报同一件事，作者会觉得根本没修。
            # 级联不走这里——级联按定义就是「旧名换新名」，相似度天然很高。
            cosmetic = cosmetic_edit_reason(old_value, new_value)
            if cosmetic:
                reject(path, cosmetic)
                continue

            trial, why = _try_apply(data, doc_type, target, new_value)
            if trial is None:
                reject(path, why)
                continue
            data = trial
            applied.append(
                WarningFixEdit(
                    field_path=target,
                    kind="fix",
                    old_value=old_value,
                    new_value=new_value,
                    reason=reason,
                )
            )
            if _is_rename(target, old_value, new_value):
                fix_old_by_path[target] = (str(old_value), str(new_value))

            # 同一份数据的镜像字段，引擎自己补
            for mirror, mirror_old, mirror_new in _mirror_edits(
                data, target, old_value, new_value
            ):
                trial, why = _try_apply(data, doc_type, mirror, mirror_new)
                if trial is None:
                    continue
                data = trial
                applied.append(
                    WarningFixEdit(
                        field_path=mirror,
                        kind="cascade",
                        old_value=mirror_old,
                        new_value=mirror_new,
                        reason="与警告字段是同一份数据的镜像（tier_system ↔ tiers_or_stages）",
                        auto=True,
                    )
                )
            continue

        # ---------- 级联 ----------
        because = str(raw.get("because") or "").strip()
        source = next(
            (p for p in fix_old_by_path if because and _same_field(data, p, because)),
            None,
        )
        if source is None:
            reject(path, "级联缺少有效的 because（必须指向本轮已采纳的警告修改）")
            continue
        if len([e for e in applied if e.kind == "cascade"]) >= MAX_CASCADES:
            reject(path, f"级联条数超过上限 {MAX_CASCADES} 条")
            continue
        if path in protected:
            reject(path, "该字段属于作者原文事实，不允许自动改写")
            continue
        if resolve_field_slot(data, path) is None:
            reject(path, "路径无法在文档中定位")
            continue
        old_value = get_field_by_path(data, path)
        if not isinstance(old_value, str) or not isinstance(new_value, str):
            reject(path, "级联只支持文本字段")
            continue
        old_name, new_name = fix_old_by_path[source]
        if old_name not in old_value:
            reject(path, "当前值里没有出现被改掉的旧名，不属于同一次改名")
            continue
        if _entity_root(path) != _entity_root(source):
            reject(
                path,
                "跨实体的同名文本不自动改（可能属于另一个实体），已列入待人工确认",
            )
            continue
        if new_value != old_value.replace(old_name, new_name):
            reject(path, "级联只允许替换旧名，不允许改写其他文字")
            continue
        trial, why = _try_apply(data, doc_type, path, new_value)
        if trial is None:
            reject(path, why)
            continue
        data = trial
        applied.append(
            WarningFixEdit(
                field_path=path,
                kind="cascade",
                old_value=old_value,
                new_value=new_value,
                reason=reason or f"随「{old_name}」改名同步",
            )
        )

    return data, applied, skipped, feedback
