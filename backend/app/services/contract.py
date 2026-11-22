"""叙事契约（NarrativeContract）：尺子，不是数据。

职责边界（v3.2）：
- 契约只回答「必须做到 / 绝对不许」，不存「谁现在知道什么」（那是 World State），
  也不存「第几章揭示什么」（那是 Plan）。
- 规则分四层（layer），只有前两层参与闸门：
    hard        确定性可判定，违反即拦截；
    structural  阈值/结构要求，未达标可被作者豁免；
    soft        只能语义评估，进评审提示与看板；
    preference  仅用于生成引导，不参与任何判定。
- 只有 `confirmed` 的规则参与闸门；模型产物默认 `proposed`。

存储（设计文档 §6.2）：
- 契约 = 平台规则包（`platform_profiles`，只读）+ 本书规则条目（`world_bibles.rules`）。
  规则**只有一份内容**，就在圣经里。
- 版本号 `projects.contract_version` 只回答「第几版确认过」，0 表示尚未确认。
- 每次确认在 `project_snapshots(kind='contract')` 写一份**引用式**快照：
  `{profile_id, profile_version, rule_refs[{rule_id, layer, content_hash}],
    behavior_constraints[], reveal_constraints[], style_constraints[]}`。
  快照不复制正文——复制一份就是存了个会漂移的副本（内容改了、版本没变，副本却
  看起来像权威记录）。`content_hash` 用来检出这种漂移。
- 草稿不升版：改规则就是改圣经，版本号原地不动；只有确认才 +1。

对文档字段的三个实现必需扩展（都写在规则对象里，不影响文档定义的字段）：
- `source`：这条规则谁定的（system / author / model）。派生规则重算时要靠它区分
  「内核推出来的」和「作者自己写的」，否则重新确认内核会覆盖作者的手写规则。
- `params`：判定器的参数（阈值、豁免窗口等）。文档的 `judge` 只给类型，阈值没地方放。
- `effective`：条款生效的章次区间，默认全书。`scope` 是文档定义的适用范围轴
  （global / character:<id> / volume:<n>），两者不是一回事。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound, VersionConflict
from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps, transaction
from app.services.contract_matcher import mentions

HARD = "hard"
STRUCTURAL = "structural"
SOFT = "soft"
PREFERENCE = "preference"
LAYERS: tuple[str, ...] = (HARD, STRUCTURAL, SOFT, PREFERENCE)
#: 旧名字：条款强度。四层的取值没变，只是文档把 tier 叫 layer。
TIERS = LAYERS

TIER_LABELS = {
    HARD: "硬规则",
    STRUCTURAL: "结构要求",
    SOFT: "软目标",
    PREFERENCE: "偏好",
}
LAYER_LABELS = TIER_LABELS

SOURCE_SYSTEM = "system"
SOURCE_AUTHOR = "author"
SOURCE_MODEL = "model"
SOURCES = (SOURCE_SYSTEM, SOURCE_AUTHOR, SOURCE_MODEL)

#: 规则状态。旧代码里的 draft / archived 是**版本级**状态，新模型里版本由
#: `projects.contract_version` 表达，规则只剩这三态。
STATUS_PROPOSED = "proposed"
STATUS_CONFIRMED = "confirmed"
STATUS_ARCHIVED = "deprecated"
RULE_STATUSES = (STATUS_PROPOSED, STATUS_CONFIRMED, STATUS_ARCHIVED)
STATUS_DRAFT = STATUS_PROPOSED  # 兼容旧调用方
STATUS_RETIRED = STATUS_ARCHIVED

#: 判定器两族（文档 6.2）。entity 族判「故事世界里合不合法」，structural 族判
#: 「这一章的工程完不完整」。硬规则只许取自 entity 族。
ENTITY_JUDGES: tuple[str, ...] = (
    "character_alive",
    "character_knows",
    "thread_open",
    "item_available",
    "timeline_order",
    "ability_ceiling",
    "resource_conservation",
    "foreshadow_window",
)
STRUCTURAL_JUDGES: tuple[str, ...] = (
    "spec_coverage",
    "must_coverage",
    "hook_planned",
    "structural_completion",
)
JUDGE_NONE = "none"
JUDGE_SEMANTIC = "semantic"
ENTITY_PREFIX = "code:entity."
STRUCTURAL_PREFIX = "code:structural."

CATEGORY_WORLD = "world"
CATEGORY_BEHAVIOR = "behavior"
CATEGORY_REVEAL = "reveal"
CATEGORY_STYLE = "style"
CATEGORIES = (CATEGORY_WORLD, CATEGORY_BEHAVIOR, CATEGORY_REVEAL, CATEGORY_STYLE)

#: 旧 `rule_key` -> 文档的 `judge`。判定器注册表仍以 rule_key 为键（豁免、闸门
#: 制品里记的都是它），judge 是它对外的类型名。
LEGACY_RULE_KEY_TO_JUDGE: dict[str, str] = {
    "knowledge.permission": "code:entity.character_knows",
    "knowledge.causality": "code:entity.character_knows",
    "timeline.order": "code:entity.timeline_order",
    "entities.exit": "code:entity.character_alive",
    "spec.coverage": "code:structural.spec_coverage",
    "goal.must_happen_coverage": "code:structural.must_coverage",
    "hook.planned": "code:structural.hook_planned",
    "structural.completion": "code:structural.structural_completion",
}
JUDGE_TO_RULE_KEY: dict[str, str] = {
    "code:entity.character_alive": "entities.exit",
    "code:entity.timeline_order": "timeline.order",
    "code:structural.spec_coverage": "spec.coverage",
    "code:structural.must_coverage": "goal.must_happen_coverage",
    "code:structural.hook_planned": "hook.planned",
    "code:structural.structural_completion": "structural.completion",
}
#: `character_knows` 一族有两个检查：「能不能用」（permission，默认）与
#: 「获得有没有来源」（causality，靠 params.check 区分）。
KNOWLEDGE_CHECK_CAUSALITY = "causality"

#: 判定器签名：只读数据，返回违规清单（空表示通过）。
RuleEvaluator = Callable[[AsyncSession, str, str, dict[str, Any]], Awaitable[list[dict[str, Any]]]]


# ---------------------------------------------------------------------------
# 规则规整
# ---------------------------------------------------------------------------
def rule_hash(content: str) -> str:
    """规则正文的哈希。快照只存它，用来检出「内容改了但版本没变」。"""
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def _as_int(value: Any, default: int | None) -> int | None:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _judge_from_legacy(rule_key: str | None) -> str:
    if not rule_key:
        return JUDGE_NONE
    return LEGACY_RULE_KEY_TO_JUDGE.get(str(rule_key), JUDGE_NONE)


def normalize_rule(
    raw: dict[str, Any],
    index: int = 0,
    *,
    default_source: str = SOURCE_AUTHOR,
    effective_from_chapter: int = 1,
    effective_to_chapter: int | None = None,
) -> dict[str, Any]:
    """把任意来源的规则规整成文档 §6.2 的 ContractRule。

    容忍三种历史形状（老契约条款 `{tier,text,rule_key}`、老圣经规则
    `{rule_type,params,hard}`、已经是新形状），因为读路径上随时可能碰到
    没经过迁移的行——静默丢掉作者写过的规则比报错更难查。
    """
    if not isinstance(raw, dict):
        raw = {}

    rule_id = str(raw.get("id") or "").strip() or f"clause_{index + 1}"

    content = str(raw.get("content") or raw.get("text") or "").strip()
    if not content and raw.get("rule_type"):
        # 老圣经规则没有正文，只有类型名；用类型名兜底，至少不丢条目。
        content = str(raw["rule_type"])

    layer = str(raw.get("layer") or raw.get("tier") or "").strip().lower()
    if layer not in LAYERS:
        layer = SOFT

    judge = str(raw.get("judge") or "").strip()
    if not judge:
        judge = _judge_from_legacy(raw.get("rule_key"))
        if judge == JUDGE_NONE and raw.get("rule_type"):
            judge = (
                f"{ENTITY_PREFIX}{raw['rule_type']}"
                if str(raw["rule_type"]) in ENTITY_JUDGES
                else JUDGE_NONE
            )

    params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
    params = dict(params)

    status = str(raw.get("status") or "").strip().lower()
    if status not in RULE_STATUSES:
        # 旧字段 `confirmation` 优先：它是条款级的显式表态，比从 source 推断可靠
        # （`confirmation: "draft"` 的来源可能写着 author，但作者还没确认）。
        confirmation = str(raw.get("confirmation") or "").strip().lower()
        source = str(raw.get("source") or default_source).strip().lower()
        if source not in SOURCES:
            source = default_source
        if confirmation:
            status = (
                STATUS_CONFIRMED
                if confirmation == STATUS_CONFIRMED
                else STATUS_PROPOSED
            )
        else:
            status = (
                STATUS_CONFIRMED
                if source in (SOURCE_SYSTEM, SOURCE_AUTHOR)
                else STATUS_PROPOSED
            )
    source = str(raw.get("source") or default_source).strip().lower()
    if source not in SOURCES:
        source = default_source

    category = str(raw.get("category") or CATEGORY_WORLD).strip().lower()
    if category not in CATEGORIES:
        category = CATEGORY_WORLD

    effective = raw.get("effective") if isinstance(raw.get("effective"), dict) else {}
    start = _as_int(effective.get("from_chapter"), effective_from_chapter)
    end = _as_int(effective.get("to_chapter"), effective_to_chapter)

    name = str(raw.get("name") or "").strip() or rule_id

    return {
        "id": rule_id,
        "name": name,
        "content": content,
        "layer": layer,
        "judge": judge,
        "params": params,
        "category": category,
        "scope": str(raw.get("scope") or "global"),
        "status": status,
        "exceptions": _as_str_list(raw.get("exceptions")),
        "version": _as_int(raw.get("version"), 1) or 1,
        "source": source,
        "effective": {"from_chapter": start or 1, "to_chapter": end},
    }


def validate_clauses(
    clauses: list[dict[str, Any]],
    *,
    effective_from_chapter: int = 1,
    effective_to_chapter: int | None = None,
) -> dict[str, Any]:
    """把任意来源的规则规整成可判定结构，并返回 `{rules, clauses, errors, warnings}`。

    这里不抛错：保存契约时把问题存进校验结果，作者看得到「哪条进不了闸门」；
    真正拦人的地方是闸门，不是保存动作。

    `rules` 与 `clauses` 是同一份数据（`clauses` 是旧名字）。
    """
    normalized: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()

    for index, raw in enumerate(clauses or []):
        if not isinstance(raw, dict):
            errors.append(f"第 {index + 1} 条不是对象")
            continue
        rule = normalize_rule(
            raw,
            index,
            effective_from_chapter=effective_from_chapter,
            effective_to_chapter=effective_to_chapter,
        )
        rule_id = rule["id"]
        if rule_id in seen:
            errors.append(f"规则 id 重复：{rule_id}")
            continue
        seen.add(rule_id)

        if str(raw.get("layer") or raw.get("tier") or "").strip().lower() not in LAYERS:
            raw_layer = str(raw.get("layer") or raw.get("tier") or "").strip().lower()
            errors.append(f"{rule_id} 的 layer 非法：{raw_layer or '空'}")
            continue

        if not rule["content"]:
            errors.append(f"{rule_id} 缺少规则正文")
            continue

        effective = rule["effective"]
        if effective["to_chapter"] is not None and effective["to_chapter"] < effective["from_chapter"]:
            errors.append(
                f"{rule_id} 的生效区间倒置"
                f"（{effective['from_chapter']} > {effective['to_chapter']}）"
            )
            continue

        if rule["layer"] in (HARD, STRUCTURAL):
            label = str(raw.get("rule_key") or "").strip() or rule["judge"]
            if rule["judge"] == JUDGE_NONE and not raw.get("rule_key"):
                warnings.append(
                    f"{rule_id} 是{rule['layer']}规则但没有绑定判定器，闸门无法检查；"
                    "请改成 soft/preference，或补 judge"
                )
            elif evaluator_key(rule) is None:
                warnings.append(f"{rule_id} 绑定了未知判定器 {label}，闸门将忽略该条")

        normalized.append(rule)

    return {
        "rules": normalized,
        "clauses": normalized,
        "errors": errors,
        "warnings": warnings,
    }


def _confirmed_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """确认是**版本级**动作，但闸门读的是**规则级** status。

    两者不同步时会出现一个静默的洞：作者确认了这一版契约，版本号进了生效链，
    规则却还写着 proposed —— 于是闸门把每一条都判成「未确认 → 判不了」，
    作者以为规则在管，实际上一条都没检查。
    """
    return [
        {**rule, "status": STATUS_CONFIRMED}
        if rule.get("status") != STATUS_ARCHIVED
        else rule
        for rule in rules
    ]


def default_clauses() -> list[dict[str, Any]]:
    """平台不变量 + 与题材无关的结构要求。

    不写任何提示语，也不含题材判断：换任何题材这套默认值都成立。
    `system` 来源的硬规则无需作者确认即可拦截，因为它们就是四个不变量本身。
    """
    return [
        {
            "id": "system.knowledge_permission",
            "name": "不得使用未获得的知识",
            "category": CATEGORY_REVEAL,
            "layer": HARD,
            "content": "角色不得使用其尚未获得的知识行动。",
            "judge": "code:entity.character_knows",
            "params": {"excerpt_match": 0.85},
            "source": SOURCE_SYSTEM,
        },
        {
            "id": "system.spec_coverage",
            "name": "必须呈现的事实有且只有一个主呈现",
            "category": CATEGORY_WORLD,
            "layer": HARD,
            "content": "每条必须呈现的事实，在拍子里必须恰好有一个主呈现。",
            "judge": "code:structural.spec_coverage",
            "params": {},
            "source": SOURCE_SYSTEM,
        },
        {
            "id": "system.must_happen",
            "name": "计划内事实必须兑现",
            "category": CATEGORY_WORLD,
            "layer": STRUCTURAL,
            "content": "本章计划内的事实必须全部兑现，未兑现需作者豁免。",
            "judge": "code:structural.must_coverage",
            "params": {"threshold": 1.0},
            "source": SOURCE_SYSTEM,
        },
        {
            "id": "system.hook_planned",
            "name": "章节必须规划钩子",
            "category": CATEGORY_WORLD,
            "layer": STRUCTURAL,
            "content": "进入推进流程的章节必须规划钩子。",
            "judge": "code:structural.hook_planned",
            "params": {},
            "source": SOURCE_SYSTEM,
        },
        {
            "id": "system.structural_completion",
            "name": "结构完成度达标",
            "category": CATEGORY_WORLD,
            "layer": STRUCTURAL,
            "content": "推进阶段的章节结构完成度需达到阈值。",
            "judge": "code:structural.structural_completion",
            "params": {"threshold": 0.9},
            "source": SOURCE_SYSTEM,
        },
    ]


# ---------------------------------------------------------------------------
# 判定器选择
# ---------------------------------------------------------------------------
def evaluator_key(rule: dict[str, Any]) -> str | None:
    """规则 -> 判定器注册表的键。没有实现对应检查的返回 None（判不了）。"""
    judge = str(rule.get("judge") or JUDGE_NONE)
    if judge == "code:entity.character_knows":
        params = rule.get("params") or {}
        if str(params.get("check") or "").lower() == KNOWLEDGE_CHECK_CAUSALITY:
            return "knowledge.causality"
        return "knowledge.permission"
    return JUDGE_TO_RULE_KEY.get(judge)


def _eval_view(rule: dict[str, Any]) -> dict[str, Any]:
    """闸门读的视图：在文档字段上补 `tier` / `rule_key` 两个旧名字。

    存的是 layer/judge（文档口径），判的是 tier/rule_key（判定器口径）——
    映射只在这一处发生，别的模块不必知道两套名字的对应关系。
    """
    layer = str(rule.get("layer") or rule.get("tier") or SOFT)
    judge = str(rule.get("judge") or JUDGE_NONE)
    return {
        **rule,
        "layer": layer,
        "tier": layer,
        "judge": judge,
        "rule_key": evaluator_key(rule) or rule.get("rule_key") or judge,
        "status": str(rule.get("status") or STATUS_PROPOSED),
    }


# ---------------------------------------------------------------------------
# 读写：world_bibles.rules + project_snapshots(kind='contract')
# ---------------------------------------------------------------------------
_PROJECT_SQL = """
    SELECT id, contract_version, platform_id, archived_at
      FROM projects
     WHERE id = :pid
"""

_SNAPSHOT_COLUMNS = "version, snapshot, change_reason, created_at, created_by"


def _coerce_rule(raw: Any, index: int) -> dict[str, Any]:
    return normalize_rule(raw if isinstance(raw, dict) else {}, index)


async def _lock_project(session: AsyncSession, project_id: str) -> dict[str, Any]:
    row = await fetch_one(session, _PROJECT_SQL + " FOR UPDATE", pid=project_id)
    if not row or row["archived_at"] is not None:
        raise NotFound("project not found", details={"project_id": project_id})
    return row


async def _bible(session: AsyncSession, project_id: str, *, create: bool = False) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT id, rules, current_version FROM world_bibles WHERE project_id = :pid",
        pid=project_id,
    )
    if row or not create:
        return row
    # 老项目可能没有圣经行；`fk_bible_current_version` 是延迟外键，提交前必须
    # 有对应的版本行，所以两行一起补。
    await session.execute(
        text("INSERT INTO world_bibles (project_id, current_version) VALUES (:pid, 1)"),
        {"pid": project_id},
    )
    await session.execute(
        text(
            """
            INSERT INTO world_bible_versions
                (project_id, version, snapshot, change_reason)
            VALUES (:pid, 1, '{}'::jsonb, '写契约时补建圣经')
            """
        ),
        {"pid": project_id},
    )
    return await fetch_one(
        session,
        "SELECT id, rules, current_version FROM world_bibles WHERE project_id = :pid",
        pid=project_id,
    )


async def _rules(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    bible = await _bible(session, project_id)
    raw = (bible or {}).get("rules") or []
    return [_coerce_rule(item, index) for index, item in enumerate(raw)]


async def _write_rules(
    session: AsyncSession,
    project_id: str,
    rules: list[dict[str, Any]],
    *,
    user_id: str | None = None,
) -> None:
    await _bible(session, project_id, create=True)
    await session.execute(
        text(
            "UPDATE world_bibles SET rules = CAST(:rules AS JSONB), updated_at = now() "
            "WHERE project_id = :pid"
        ),
        {"pid": project_id, "rules": json_dumps(rules)},
    )


def _merge_rules(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    *,
    mode: str,
) -> list[dict[str, Any]]:
    """把新规则并进圣经。

    - `merge`：按 id 覆盖，其余保留。作者/模型「提议几条」走这条。
    - `derived`：整批替换**派生规则**（source != author），作者的规则原样保留。
      内核重新确认时走这条——否则重新推导一次就会把作者手写的规则冲掉。
    """
    if mode == "derived":
        kept = [rule for rule in existing if rule.get("source") == SOURCE_AUTHOR]
        replaced = {rule["id"] for rule in incoming}
        kept = [rule for rule in kept if rule["id"] not in replaced]
    else:
        kept = list(existing)

    by_id = {rule["id"]: rule for rule in kept}
    order = [rule["id"] for rule in kept]
    for rule in incoming:
        if rule["id"] not in by_id:
            order.append(rule["id"])
        by_id[rule["id"]] = rule
    return [by_id[rule_id] for rule_id in order]


def _snapshot_body(
    rules: list[dict[str, Any]],
    *,
    profile_id: str | None,
    profile_version: int,
) -> dict[str, Any]:
    """引用式快照：只存 rule_id / layer / content_hash，正文留在圣经里。"""
    live = [rule for rule in rules if rule.get("status") != STATUS_ARCHIVED]

    def ref(rule: dict[str, Any]) -> dict[str, Any]:
        return {
            "rule_id": rule["id"],
            "layer": rule["layer"],
            "content_hash": rule_hash(rule["content"]),
        }

    def project(category: str) -> list[dict[str, Any]]:
        return [ref(rule) for rule in live if rule.get("category") == category]

    return {
        "profile_id": profile_id,
        "profile_version": int(profile_version or 0),
        "rule_refs": [ref(rule) for rule in live],
        "behavior_constraints": project(CATEGORY_BEHAVIOR),
        "reveal_constraints": project(CATEGORY_REVEAL),
        "style_constraints": project(CATEGORY_STYLE),
    }


async def _profile(
    session: AsyncSession, platform_id: str | None
) -> tuple[str | None, int]:
    if not platform_id:
        return None, 0
    row = await fetch_one(
        session,
        "SELECT id, version FROM platform_profiles WHERE id = :pid",
        pid=platform_id,
    )
    if not row:
        return str(platform_id), 0
    return str(row["id"]), int(row["version"] or 0)


async def _snapshot_at(
    session: AsyncSession, project_id: str, version: int
) -> dict[str, Any] | None:
    return await fetch_one(
        session,
        f"SELECT {_SNAPSHOT_COLUMNS} FROM project_snapshots "
        "WHERE project_id = :pid AND kind = 'contract' AND version = :v",
        pid=project_id,
        v=int(version),
    )


def _has_draft(rules: list[dict[str, Any]], snapshot: dict[str, Any] | None) -> bool:
    current = {
        rule["id"]: rule_hash(rule["content"])
        for rule in rules
        if rule.get("status") != STATUS_ARCHIVED
    }
    if snapshot is None:
        return bool(current)
    stored = {
        str(ref.get("rule_id")): str(ref.get("content_hash"))
        for ref in (snapshot.get("snapshot") or {}).get("rule_refs") or []
    }
    return current != stored


def _resolve(
    snapshot: dict[str, Any] | None, rules: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """快照引用 -> 当前正文。返回 (条款视图, 内容漂移的 rule_id, 已消失的 rule_id)。

    内容以圣经为准（那是唯一一份），漂移只报告不替换——把旧内容当成权威会让
    作者改了规则却看到闸门按老规则判。
    """
    body = (snapshot or {}).get("snapshot") or {}
    by_id = {rule["id"]: rule for rule in rules}
    clauses: list[dict[str, Any]] = []
    drift: list[str] = []
    missing: list[str] = []
    for ref in body.get("rule_refs") or []:
        rule_id = str(ref.get("rule_id"))
        rule = by_id.get(rule_id)
        if not rule or rule.get("status") == STATUS_ARCHIVED:
            missing.append(rule_id)
            continue
        if rule_hash(rule["content"]) != str(ref.get("content_hash")):
            drift.append(rule_id)
        clauses.append(_eval_view(rule))
    return clauses, drift, missing


def _source_of(rules: list[dict[str, Any]]) -> str:
    """这套规则谁定的——只看**真正进闸门**的那部分。

    带 `judge=none` 的规则是注释（世界怎么运转、文风偏好），不参与判定；
    把它们算进来会让一个刚建好、作者一个字没写的项目显示「作者定的规则」。
    """
    live = [rule for rule in rules if rule.get("status") != STATUS_ARCHIVED]
    if not live:
        return SOURCE_MODEL
    judging = [rule for rule in live if evaluator_key(rule)] or live
    sources = {rule.get("source") for rule in judging}
    if sources == {SOURCE_SYSTEM}:
        return SOURCE_SYSTEM
    if SOURCE_AUTHOR in sources:
        return SOURCE_AUTHOR
    return SOURCE_MODEL


async def _commit_version(
    session: AsyncSession,
    project_id: str,
    project: dict[str, Any],
    rules: list[dict[str, Any]],
    *,
    user_id: str | None,
    change_reason: str | None,
) -> int:
    """升一版：写快照 + 更新 projects.contract_version。

    先算版本号再写快照，顺序不能反：快照里的 version 必须与 projects 指向的
    那一版一致，否则「当前版本」指向一份不存在的快照。
    """
    current = int(project["contract_version"] or 0)
    new_version = current + 1
    profile_id, profile_version = await _profile(session, project["platform_id"])
    await session.execute(
        text(
            """
            INSERT INTO project_snapshots
                (project_id, kind, version, snapshot, change_reason, created_by)
            VALUES
                (:pid, 'contract', :version, CAST(:body AS JSONB), :reason, :uid)
            """
        ),
        {
            "pid": project_id,
            "version": new_version,
            "body": json_dumps(
                _snapshot_body(
                    rules, profile_id=profile_id, profile_version=profile_version
                )
            ),
            "reason": change_reason,
            "uid": user_id,
        },
    )
    await session.execute(
        text("UPDATE projects SET contract_version = :v, updated_at = now() WHERE id = :pid"),
        {"pid": project_id, "v": new_version},
    )
    return new_version


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
async def current_contract(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """圣经里的当前规则 + 它相对已确认版本是不是草稿。

    返回 `{rules, clauses, version, confirmed, has_draft, validation}`：
    - `rules` 是圣经里的内容（作者可能刚改过、还没确认）；
    - `version` 是**已确认**的版本号，0 表示从没确认过；
    - `confirmed` 是第 `version` 版快照（没有则 None）。
    """
    project = await fetch_one(session, _PROJECT_SQL, pid=project_id)
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})
    rules = await _rules(session, project_id)
    version = int(project["contract_version"] or 0)
    snapshot = await _snapshot_at(session, project_id, version) if version else None
    validation = validate_clauses(rules)
    return {
        "rules": rules,
        "clauses": [_eval_view(rule) for rule in rules],
        "version": version,
        "confirmed": snapshot,
        "has_draft": _has_draft(rules, snapshot),
        "validation": {
            "errors": validation["errors"],
            "warnings": validation["warnings"],
        },
        "blank": not rules,
    }


async def active_contract(session: AsyncSession, project_id: str) -> dict[str, Any] | None:
    """当前**生效**的契约 = 第 contract_version 版快照的引用 + 圣经里的正文。

    从没确认过返回 None。快照引用到但圣经里已经没有的规则进 `missing`（判不了），
    正文改过的进 `drift`（照新内容判，但要让作者看见「版本没变、内容变了」）。
    """
    project = await fetch_one(session, _PROJECT_SQL, pid=project_id)
    if not project:
        return None
    version = int(project["contract_version"] or 0)
    if not version:
        return None
    snapshot = await _snapshot_at(session, project_id, version)
    if not snapshot:
        return None
    rules = await _rules(session, project_id)
    clauses, drift, missing = _resolve(snapshot, rules)
    body = snapshot.get("snapshot") or {}
    return {
        "version": version,
        "status": STATUS_CONFIRMED,
        "source": _source_of([rule for rule in rules if rule["id"] in {
            str(ref.get("rule_id")) for ref in body.get("rule_refs") or []
        }]),
        "rules": rules,
        "clauses": clauses,
        "snapshot": body,
        "drift": drift,
        "missing": missing,
        "profile_id": body.get("profile_id"),
        "profile_version": body.get("profile_version"),
        "created_at": snapshot["created_at"],
        "change_reason": snapshot["change_reason"],
    }


async def contract_versions(
    session: AsyncSession, project_id: str
) -> list[dict[str, Any]]:
    """版本历史（新到旧）。版本只是「第几版确认过」，所以全部是已确认版本。"""
    rows = await fetch_all(
        session,
        f"SELECT {_SNAPSHOT_COLUMNS} FROM project_snapshots "
        "WHERE project_id = :pid AND kind = 'contract' ORDER BY version DESC",
        pid=project_id,
    )
    project = await fetch_one(session, _PROJECT_SQL, pid=project_id)
    current = int((project or {}).get("contract_version") or 0)
    out: list[dict[str, Any]] = []
    for row in rows:
        body = row["snapshot"] if isinstance(row["snapshot"], dict) else {}
        out.append(
            {
                "version": int(row["version"]),
                "status": STATUS_CONFIRMED
                if int(row["version"]) == current
                else STATUS_ARCHIVED,
                "snapshot": body,
                "rule_count": len(body.get("rule_refs") or []),
                "change_reason": row["change_reason"],
                "created_at": row["created_at"],
                "created_by": row["created_by"],
            }
        )
    return out


def clauses_for_chapter(
    contract: dict[str, Any] | None, chapter_no: int | None
) -> list[dict[str, Any]]:
    """只返回对该章生效的条款；生效区间是为了「改完要重查什么」，不是权限。"""
    if not contract:
        return []
    out: list[dict[str, Any]] = []
    for clause in contract.get("clauses") or contract.get("rules") or []:
        if not isinstance(clause, dict):
            continue
        effective = clause.get("effective") or {}
        start = _as_int(effective.get("from_chapter"), 1) or 1
        end = _as_int(effective.get("to_chapter"), None)
        if chapter_no is None:
            out.append(clause)
            continue
        if chapter_no < start:
            continue
        if end is not None and chapter_no > end:
            continue
        out.append(clause)
    return out


def tier_summary(clauses: list[dict[str, Any]]) -> dict[str, int]:
    summary = {layer: 0 for layer in LAYERS}
    for clause in clauses:
        layer = str(clause.get("layer") or clause.get("tier") or "")
        if layer in summary:
            summary[layer] += 1
    return summary


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------
async def create_contract(
    session: AsyncSession,
    project_id: str,
    clauses: list[dict[str, Any]],
    *,
    source: str = SOURCE_MODEL,
    status: str = STATUS_PROPOSED,
    user_id: str | None = None,
    effective_from_chapter: int = 1,
    effective_to_chapter: int | None = None,
    extra_warnings: list[str] | None = None,
) -> dict[str, Any]:
    async with transaction(session):
        return await insert_contract(
            session,
            project_id,
            clauses,
            source=source,
            status=status,
            user_id=user_id,
            effective_from_chapter=effective_from_chapter,
            effective_to_chapter=effective_to_chapter,
            extra_warnings=extra_warnings,
            mode="merge",
        )


async def insert_contract(
    session: AsyncSession,
    project_id: str,
    clauses: list[dict[str, Any]],
    *,
    source: str = SOURCE_MODEL,
    status: str = STATUS_PROPOSED,
    user_id: str | None = None,
    effective_from_chapter: int = 1,
    effective_to_chapter: int | None = None,
    extra_warnings: list[str] | None = None,
    mode: str = "derived",
    change_reason: str | None = None,
) -> dict[str, Any]:
    """在**调用方已有的事务里**写入一批规则。

    写路径（开书、建项目）已经开了事务，嵌套 `transaction()` 会提前 COMMIT
    半截状态；所以这里不自己开事务，由调用方决定边界。

    `status=confirmed` 表示「这批规则当场就是生效版本」——内核确认、开书、
    建项目都是这个用法，写规则 + 升版 + 快照必须在同一个事务里。
    """
    project = await _lock_project(session, project_id)
    validation = validate_clauses(
        clauses,
        effective_from_chapter=effective_from_chapter,
        effective_to_chapter=effective_to_chapter,
    )
    if extra_warnings:
        validation["warnings"].extend(extra_warnings)
    if validation["errors"]:
        raise HardValidationFailed(
            "契约条款不合法", details={"errors": validation["errors"]}
        )

    incoming = validation["rules"]
    confirmed = status == STATUS_CONFIRMED
    if confirmed:
        incoming = _confirmed_rules(incoming)
    if source in SOURCES:
        incoming = [{**rule, "source": source} for rule in incoming]

    existing = await _rules(session, project_id)
    merged = _merge_rules(existing, incoming, mode=mode)
    await _write_rules(session, project_id, merged, user_id=user_id)

    version = int(project["contract_version"] or 0)
    if confirmed:
        version = await _commit_version(
            session,
            project_id,
            project,
            merged,
            user_id=user_id,
            change_reason=change_reason or "契约确认",
        )

    snapshot = await _snapshot_at(session, project_id, version) if version else None
    return {
        "version": version,
        "status": STATUS_CONFIRMED if confirmed else STATUS_PROPOSED,
        "source": source if source in SOURCES else SOURCE_MODEL,
        "rules": merged,
        "clauses": [_eval_view(rule) for rule in merged],
        "has_draft": _has_draft(merged, snapshot),
        "validation": {
            "errors": validation["errors"],
            "warnings": validation["warnings"],
        },
    }


async def save_contract(
    session: AsyncSession,
    project_id: str,
    clauses: list[dict[str, Any]],
    *,
    source: str = SOURCE_AUTHOR,
    user_id: str | None = None,
    mode: str = "merge",
    change_reason: str | None = None,
) -> dict[str, Any]:
    """原地改圣经里的规则，**不升版**。

    作者每敲一次「保存」就升一版，会把版本历史变成输入历史；版本只在确认时
    才有意义。所以保存不写快照，版本号原地不动。
    """
    async with transaction(session):
        await insert_contract(
            session,
            project_id,
            clauses,
            source=source,
            status=STATUS_PROPOSED,
            user_id=user_id,
            mode=mode,
            change_reason=change_reason,
        )
        return await current_contract(session, project_id)


async def create_system_contract(
    session: AsyncSession, project_id: str, user_id: str | None = None
) -> dict[str, Any]:
    """平台不变量契约：只含 system 规则，无模型产物，可直接确认。"""
    return await insert_contract(
        session,
        project_id,
        default_clauses(),
        source=SOURCE_SYSTEM,
        status=STATUS_CONFIRMED,
        user_id=user_id,
        change_reason="平台不变量",
    )


async def ensure_system_contract(
    session: AsyncSession, project_id: str, user_id: str | None = None
) -> None:
    """老项目补默认契约（不覆盖作者已有的任何规则）。"""
    project = await fetch_one(
        session, "SELECT contract_version FROM projects WHERE id = :pid", pid=project_id
    )
    if project and int(project["contract_version"] or 0) > 0:
        return
    if await _rules(session, project_id):
        return
    await create_system_contract(session, project_id, user_id)


async def confirm_contract(
    session: AsyncSession, project_id: str, version: int | None, user_id: str | None
) -> dict[str, Any]:
    """确认当前规则：contract_version +1 并存一份引用式快照。

    `version` 是**乐观锁**：客户端把它看到的版本号带上，对不上就 409 让前端
    刷新，不拿旧界面覆盖别人刚确认的规则。
    """
    async with transaction(session):
        # 行锁就是并发保证：一个项目一行，`FOR UPDATE` 让两个并发的确认排成一队，
        # 第二个看到的是第一个提交后的 contract_version。
        project = await _lock_project(session, project_id)
        current = int(project["contract_version"] or 0)
        if version is not None and int(version) != current:
            raise VersionConflict(
                "契约已被修改，请重新载入后再确认",
                details={"expected": int(version), "current": current},
            )

        rules = await _rules(session, project_id)
        live = [rule for rule in rules if rule.get("status") != STATUS_ARCHIVED]
        if not live:
            raise HardValidationFailed(
                "契约里没有任何规则，无法确认", details={"project_id": project_id}
            )
        validation = validate_clauses(rules)
        if validation["errors"]:
            raise HardValidationFailed(
                "契约存在非法规则，先修正再确认",
                details={"errors": validation["errors"]},
            )

        rules = _confirmed_rules(rules)
        await _write_rules(session, project_id, rules, user_id=user_id)
        new_version = await _commit_version(
            session,
            project_id,
            project,
            rules,
            user_id=user_id,
            change_reason="作者确认",
        )
        snapshot = await _snapshot_at(session, project_id, new_version)

    return {
        "version": new_version,
        "status": STATUS_CONFIRMED,
        "source": _source_of(rules),
        "rules": rules,
        "clauses": [_eval_view(rule) for rule in rules],
        "has_draft": _has_draft(rules, snapshot),
        "validation": {"errors": [], "warnings": validation["warnings"]},
    }
# ---------------------------------------------------------------------------
# 判定器注册表
# ---------------------------------------------------------------------------
async def _eval_spec_coverage(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT i.id, i.entity_type, i.field,
               count(bdi.id) FILTER (WHERE bdi.is_primary AND bdi.mode = 'enact') AS primaries
        FROM delta_items i
        JOIN state_deltas d ON d.id = i.delta_id
        LEFT JOIN beat_delta_items bdi ON bdi.delta_item_id = i.id
        WHERE d.project_id = :pid AND d.chapter_id = :cid
          AND d.status = 'committed'
          AND d.branch_no = (SELECT current_branch FROM projects WHERE id = :pid)
          AND i.must_present
        GROUP BY i.id, i.entity_type, i.field
        """,
        pid=project_id,
        cid=chapter_id,
    )
    violations: list[dict[str, Any]] = []
    for row in rows:
        if int(row["primaries"] or 0) == 1:
            continue
        violations.append(
            {
                "rule_key": "spec.coverage",
                "entity_type": row["entity_type"],
                "field": row["field"],
                "delta_item_id": str(row["id"]),
                "reason": "必须呈现的事实没有恰好一个主呈现",
            }
        )
    return violations


async def _eval_knowledge_permission(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    """角色不得使用尚未获得的知识。

    只在「正文/拍子明确复述了某条他人秘密」时判定，且要求高相似度，避免把
    正常提及误判成越界。同一章内通过 `knowledge.add` 获得的认知视为已获得。
    """
    threshold = float(params.get("excerpt_match") or 0.85)

    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        return []

    knowledge = await fetch_all(
        session,
        "SELECT character_id, fact, fact_key, known_at_chapter FROM character_knowledge "
        "WHERE project_id = :pid AND character_id IS NOT NULL",
        pid=project_id,
    )
    if not knowledge:
        return []

    # 谁在本章新获得了哪条认知（投影之后 character_knowledge 已包含新事实，
    # 所以用 delta_items 的 from_value 判断「本章之前是否已知」）。
    acquired = await fetch_all(
        session,
        """
        SELECT i.entity_id AS character_id, i.entity_key, i.to_value
        FROM delta_items i
        JOIN state_deltas d ON d.id = i.delta_id
        WHERE d.project_id = :pid AND d.chapter_id = :cid
          AND d.status = 'committed'
          AND i.entity_type = 'knowledge'
        """,
        pid=project_id,
        cid=chapter_id,
    )

    beats = await fetch_all(
        session,
        """
        SELECT b.id, b.seq, b.delta_summary, s.pov_character
        FROM beats b LEFT JOIN scenes s ON s.id = b.scene_id
        WHERE b.project_id = :pid AND b.chapter_id = :cid
        ORDER BY b.seq
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not beats:
        return []

    known: dict[str, set[str]] = {}
    for row in knowledge:
        known.setdefault(str(row["character_id"]), set()).add(str(row["fact_key"]))
    for row in acquired:
        if row.get("character_id") and row.get("entity_key"):
            known.setdefault(str(row["character_id"]), set()).add(str(row["entity_key"]))

    facts: dict[str, dict[str, Any]] = {}
    for row in knowledge:
        key = str(row["fact_key"])
        entry = facts.setdefault(key, {"fact": str(row["fact"]), "holders": set()})
        entry["holders"].add(str(row["character_id"]))

    violations: list[dict[str, Any]] = []
    for beat in beats:
        pov = str(beat.get("pov_character") or "")
        segment = str(beat.get("delta_summary") or "")
        if not pov or not segment:
            continue
        for key, fact in facts.items():
            if key in known.get(pov, set()):
                continue
            # 叙事上的「首次揭示」由本章的 knowledge 变更表达；没有变更却复述
            # 他人秘密，就是越界。
            if not mentions(segment, fact["fact"], key, threshold=threshold):
                continue
            violations.append(
                {
                    "rule_key": "knowledge.permission",
                    "character_id": pov,
                    "fact_key": key,
                    "beat_id": str(beat["id"]),
                    "reason": "角色复述了尚未获得的知识",
                    "fact": fact["fact"],
                }
            )
    return violations


async def _chapter_gate_context(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any]:
    """闸门的「是否强制」口径与旧闸门保持一致。

    一章从大纲直接渲染（demo、或作者用规划稿直接成章）没有推进轮，完成度天然
    是 0；把它一并拦掉会让「没走导演台就不能渲染」变成硬规则，而 PRD 只要求
    「推进阶段达标才解锁」。
    """
    row = await fetch_one(
        session,
        """
        SELECT c.status, c.chapter_no, g.structural_completion, g.completion_detail,
               (SELECT count(*) FROM delta_items i
                JOIN state_deltas d ON d.id = i.delta_id
                WHERE d.project_id = :pid AND d.chapter_id = :cid
                  AND d.status = 'committed'
                  AND d.branch_no = (SELECT current_branch FROM projects WHERE id = :pid)
                  AND i.must_present) AS must_present
        FROM chapters c LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not row:
        return {}
    detail = row.get("completion_detail") or {}
    return {
        **row,
        "detail": detail,
        "manual": detail.get("manual_conclude"),
        "strict": row.get("status") in {"directing", "goal_reached"}
        or int(row.get("must_present") or 0) > 0,
    }


async def _eval_must_happen(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    threshold = float(params.get("threshold") or 1.0)
    context = await _chapter_gate_context(session, project_id, chapter_id)
    if not context or context["manual"] or not context["strict"]:
        return []
    detail = context["detail"]
    coverage = float(detail.get("must_happen_coverage") or 0.0)
    if coverage >= threshold:
        return []
    return [
        {
            "rule_key": "goal.must_happen_coverage",
            "reason": f"计划事实覆盖度 {coverage:.2f} < {threshold:.2f}",
            "coverage": coverage,
        }
    ]


async def _eval_hook_planned(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    context = await _chapter_gate_context(session, project_id, chapter_id)
    if not context or context["manual"] or not context["strict"]:
        return []
    if context["detail"].get("hook_planned"):
        return []
    return [{"rule_key": "hook.planned", "reason": "尚未规划钩子"}]


async def _eval_structural_completion(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    threshold = float(params.get("threshold") or 0.9)
    context = await _chapter_gate_context(session, project_id, chapter_id)
    if not context or context["manual"] or not context["strict"]:
        return []
    completion = float(context.get("structural_completion") or 0.0)
    if completion >= threshold:
        return []
    return [
        {
            "rule_key": "structural.completion",
            "reason": f"结构完成度 {completion:.2f} < {threshold:.2f}",
            "completion": completion,
        }
    ]


def _cause_is_later(row: dict[str, Any]) -> bool:
    """起因是否排在结果之后。

    顺序键是 `(loop_iteration, story_time_sort)`：先比循环轮次，同轮次再比时间轴。
    任一端没有 `story_time_sort` 时**判不了**——不能拿「没有排序值」当「顺序错了」，
    那是量具缺失，不是作者的因果错误。
    """
    cause_sort = row.get("cause_sort")
    after_sort = row.get("after_sort")
    if cause_sort is None or after_sort is None:
        return False
    cause_loop = int(row.get("cause_loop") or 1)
    after_loop = int(row.get("after_loop") or 1)
    if cause_loop != after_loop:
        return cause_loop > after_loop
    return int(cause_sort) > int(after_sort)


async def _eval_timeline_order(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    """因果先于结果：被引用为「起因」的事件不得晚于引用者（同轮次内）。

    早先这里把「本章所有带 cause_event_id 的事件」都判成违规——SQL 取了顺序值，
    却没有任何一处比较它们。等于给每一条有因果链的事件都盖了个「顺序错误」的章，
    而规则一旦被作者绑成 hard，就直接把正常内容拦死。
    """
    chapter = await fetch_one(
        session,
        "SELECT chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        return []
    rows = await fetch_all(
        session,
        """
        SELECT e.id, e.cause_event_id, e.story_time_sort AS after_sort,
               e.loop_iteration AS after_loop,
               c.story_time_sort AS cause_sort,
               c.loop_iteration AS cause_loop
        FROM timeline_events e
        LEFT JOIN timeline_events c
               ON c.id = e.cause_event_id AND c.project_id = e.project_id
        WHERE e.project_id = :pid AND e.chapter_no = :no
          AND e.cause_event_id IS NOT NULL
        """,
        pid=project_id,
        no=int(chapter["chapter_no"]),
    )
    violations: list[dict[str, Any]] = []
    for row in rows:
        if row.get("cause_sort") is None and row.get("cause_loop") is None:
            # 起因事件查不到（跨项目或已删）：判不了，不冒充违规。
            continue
        if not _cause_is_later(row):
            continue
        violations.append(
            {
                "rule_key": "timeline.order",
                "event_id": str(row["id"]),
                "cause_event_id": str(row["cause_event_id"]),
                "reason": "起因排在结果之后",
            }
        )
    return violations


async def _eval_knowledge_causality(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    """角色不能知道本章尚未发生的事之后的真相（揭示不得早于获得）。"""
    chapter = await fetch_one(
        session,
        "SELECT chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        return []
    rows = await fetch_all(
        session,
        "SELECT id, character_id, fact_key, known_at_chapter FROM character_knowledge "
        "WHERE project_id = :pid AND known_at_chapter > :n",
        pid=project_id,
        n=int(chapter["chapter_no"]),
    )
    return [
        {
            "rule_key": "knowledge.causality",
            "character_id": str(row["character_id"]),
            "fact_key": row["fact_key"],
            "reason": "认知的获得章次晚于当前章次",
        }
        for row in rows
    ]


async def _eval_entities_exit(
    session: AsyncSession, project_id: str, chapter_id: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    """死了/失踪的人不能在本章以在场身份行动。

    `returns_after_chapter` 是**可选**的豁免窗口（角色在那一章之后回归，之前的
    缺席是伏笔不是错误）。早先它的默认值是 0，于是 `chapter_no > 0` 恒成立、
    规则永远返回空——一条看起来存在、实际从不生效的判定器。没写这个参数就是
    「不回归」，规则照常生效。
    """
    returns_after = params.get("returns_after_chapter")
    chapter = await fetch_one(
        session,
        "SELECT chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        return []
    if returns_after is not None and int(chapter["chapter_no"]) > int(returns_after):
        return []
    rows = await fetch_all(
        session,
        """
        SELECT c.id, c.name
        FROM characters c
        JOIN scenes s ON s.project_id = c.project_id AND s.chapter_id = :cid
        WHERE c.project_id = :pid AND c.status IN ('dead', 'missing')
          AND s.pov_character = c.id
        """,
        pid=project_id,
        cid=chapter_id,
    )
    return [
        {
            "rule_key": "entities.exit",
            "character_id": str(row["id"]),
            "reason": f"{row['name']} 已死亡/失踪却仍是本章 POV",
        }
        for row in rows
    ]


RULE_REGISTRY: dict[str, RuleEvaluator] = {
    "spec.coverage": _eval_spec_coverage,
    "knowledge.permission": _eval_knowledge_permission,
    "goal.must_happen_coverage": _eval_must_happen,
    "hook.planned": _eval_hook_planned,
    "structural.completion": _eval_structural_completion,
    "timeline.order": _eval_timeline_order,
    "knowledge.causality": _eval_knowledge_causality,
    "entities.exit": _eval_entities_exit,
}

#: 判定器版本。改任何一个 evaluator 的判定口径都要递增——闸门结果制品里记着它，
#: 事后才能回答「这条正文当时是按哪一版判定器过的」。
RULE_REGISTRY_VERSION = 1


# ---------------------------------------------------------------------------
# 闸门求值（G4-A / G6 共用）
# ---------------------------------------------------------------------------
async def waivers_for(
    session: AsyncSession,
    project_id: str,
    gate: str,
    chapter_id: str | None = None,
    chapter_no: int | None = None,
) -> list[dict[str, Any]]:
    """G6 天然继承它之前所有闸门留下的豁免。

    前期任何一道硬闸放行过的东西，最终提交那一步都得认得——否则作者在 Gulation4-A
    批的豁免会在定稿时再次变成拦截，等于「点了同意也没用」。显式写在 G6 上的
    豁免同样生效。
    """
    gates = ["G4-A", "G4-B", "G5", "G6"] if gate == "G6" else [gate]
    rows = await fetch_all(
        session,
        """
        SELECT id, gate, rule_key, scope, reason, approved_by, expires_at
        FROM gate_waivers
        WHERE project_id = :pid AND gate = ANY(CAST(:gates AS TEXT[])) AND revoked_at IS NULL
          AND (expires_at IS NULL OR expires_at > now())
        ORDER BY created_at
        """,
        pid=project_id,
        gates=gates,
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        scope = row.get("scope") or {}
        if not _waiver_covers(scope, chapter_id, chapter_no):
            continue
        out.append(row)
    return out


async def governing_waivers(
    session: AsyncSession, project_id: str, chapter_id: str
) -> list[dict[str, Any]]:
    """本章所有生效闸门上、真正罩住本章的豁免（定稿记录要留这份快照）。"""
    rows = await fetch_all(
        session,
        """
        SELECT w.id, w.gate, w.rule_key, w.scope, w.reason, w.approved_by, w.expires_at,
               c.chapter_no
        FROM gate_waivers w
        JOIN chapters c ON c.id = :cid AND c.project_id = w.project_id
        WHERE w.project_id = :pid AND w.revoked_at IS NULL
          AND (w.expires_at IS NULL OR w.expires_at > now())
        ORDER BY w.created_at
        """,
        pid=project_id,
        cid=chapter_id,
    )
    return [
        row for row in rows if _waiver_covers(row.get("scope") or {}, chapter_id, row.get("chapter_no"))
    ]


def _waiver_covers(
    scope: dict[str, Any], chapter_id: str | None, chapter_no: int | None
) -> bool:
    if not scope:
        return True
    scoped_chapter = scope.get("chapter_id")
    if scoped_chapter:
        return bool(chapter_id) and str(scoped_chapter) == str(chapter_id)
    scoped_no = scope.get("chapter_no")
    if scoped_no is not None:
        return chapter_no is not None and int(scoped_no) == int(chapter_no)
    start = scope.get("from_chapter")
    end = scope.get("to_chapter")
    if start is not None or end is not None:
        if chapter_no is None:
            return False
        if start is not None and int(chapter_no) < int(start):
            return False
        return not (end is not None and int(chapter_no) > int(end))
    return True


def _waived(violation: dict[str, Any], waivers: list[dict[str, Any]]) -> dict[str, Any] | None:
    for waiver in waivers:
        if str(waiver.get("rule_key")) == str(violation.get("rule_key")):
            return waiver
    return None


async def evaluate_gate(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    gate: str = "G4-A",
    clauses: list[dict[str, Any]] | None = None,
    persist: bool = False,
) -> dict[str, Any]:
    """按条款强度求值：hard 违规拦截；structural 未达标需豁免；soft/preference 只记录。

    三种结论，不是两种：`violations`（判了，不通过）、`waived`（判了，不通过但被豁免）、
    `unverifiable`（**没判**）。第三类不能混进前两类——把「没有判定器」当成「违规」，
    作者会去修一个根本没人检查的问题；当成「通过」，闸门就成了摆设。
    """
    chapter = await fetch_one(
        session,
        "SELECT chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    chapter_no = int(chapter["chapter_no"])

    contract = await active_contract(session, project_id)
    if clauses is None:
        clauses = clauses_for_chapter(contract, chapter_no)
        if not clauses:
            # 尚未确认契约：至少让平台不变量生效（四个不变量不依赖作者确认）。
            clauses = [
                _eval_view(clause)
                for clause in validate_clauses(default_clauses())["rules"]
                if clause["source"] == SOURCE_SYSTEM
            ]
    else:
        # 显式传入的条款可能来自旧形状（tier/text/confirmation），统一过一遍视图。
        clauses = [
            _eval_view(_coerce_rule(clause, index))
            for index, clause in enumerate(clauses)
        ]

    waivers = await waivers_for(session, project_id, gate, chapter_id, chapter_no)

    violations: list[dict[str, Any]] = []
    waived: list[dict[str, Any]] = []
    unverifiable: list[dict[str, Any]] = []
    checked: list[str] = []

    for rule_id in (contract or {}).get("missing") or []:
        unverifiable.append(
            {
                "clause_id": rule_id,
                "reason": "规则已从圣经中移除",
                "reason_kind": "rule_missing",
            }
        )

    for clause in clauses:
        layer = clause.get("layer") or clause.get("tier")
        rule_key = clause.get("rule_key")
        if layer not in (HARD, STRUCTURAL):
            continue
        if clause.get("status") != STATUS_CONFIRMED:
            unverifiable.append(
                {
                    "clause_id": clause.get("id"),
                    "reason": "未确认",
                    "reason_kind": "unconfirmed",
                }
            )
            continue
        evaluator = RULE_REGISTRY.get(str(rule_key)) if rule_key else None
        if evaluator is None:
            unverifiable.append(
                {
                    "clause_id": clause.get("id"),
                    "reason": f"无判定器（{rule_key or '未绑定'}）",
                    "reason_kind": "no_evaluator",
                }
            )
            continue
        checked.append(str(rule_key))
        for violation in await evaluator(
            session, project_id, chapter_id, clause.get("params") or {}
        ):
            violation["tier"] = layer
            violation["layer"] = layer
            violation["clause_id"] = clause.get("id")
            waiver = _waived(violation, waivers)
            if waiver:
                violation["waiver_id"] = str(waiver["id"])
                violation["waiver_reason"] = waiver.get("reason")
                waived.append(violation)
            else:
                violations.append(violation)

    hard_failures = [v for v in violations if v.get("tier") == HARD]
    structural_failures = [v for v in violations if v.get("tier") == STRUCTURAL]
    result: dict[str, Any] = {
        "gate": gate,
        "chapter_no": chapter_no,
        "contract_version": int(contract["version"]) if contract else 0,
        "contract_confirmed": bool(contract),
        # 版本没变、正文改过：闸门按新内容判，但作者必须看得见这件事。
        "contract_drift": list((contract or {}).get("drift") or []),
        "checked_rules": sorted(set(checked)),
        "violations": violations,
        "hard_failures": hard_failures,
        "structural_failures": structural_failures,
        "waived": waived,
        "unverifiable": unverifiable,
        # 兼容旧调用方：`skipped` 曾经把「未确认」和「无判定器」混在一起，
        # 现在两者都在 `unverifiable` 里并带 `reason_kind`。
        "skipped": unverifiable,
        "rule_versions": {
            "registry_version": RULE_REGISTRY_VERSION,
            "contract_version": int(contract["version"]) if contract else 0,
            "rules": sorted(set(checked)),
        },
        "passed": not hard_failures and not structural_failures,
    }
    if persist:
        result["gate_result_id"] = await record_gate_result(
            session, project_id, chapter_id, result
        )
    return result


async def record_gate_result(
    session: AsyncSession,
    project_id: str,
    chapter_id: str | None,
    result: dict[str, Any],
) -> str:
    """把一次闸门求值落成可引用的制品，返回 `gate_result_id`。

    制品与求值在**同一个事务**里写：定稿失败回滚时，制品也跟着回滚——否则会留下
    「一条通过了的闸门结果，但那一版正文没定稿」的假证据。
    """
    row = await fetch_one(
        session,
        """
        INSERT INTO gate_results
            (project_id, chapter_id, chapter_no, gate, contract_version,
             rule_versions, passed, hard_failures, structural_failures,
             waived_count, unverifiable_count, result)
        VALUES
            (:pid, :cid, :chapter_no, :gate, :contract_version,
             CAST(:rule_versions AS JSONB), :passed, :hard, :structural,
             :waived, :unverifiable, CAST(:result AS JSONB))
        RETURNING id
        """,
        pid=project_id,
        cid=chapter_id,
        chapter_no=result.get("chapter_no"),
        gate=result["gate"],
        contract_version=int(result.get("contract_version") or 0),
        rule_versions=json_dumps(result.get("rule_versions") or {}),
        passed=bool(result.get("passed")),
        hard=len(result.get("hard_failures") or []),
        structural=len(result.get("structural_failures") or []),
        waived=len(result.get("waived") or []),
        unverifiable=len(result.get("unverifiable") or []),
        result=json_dumps(
            {
                key: value
                for key, value in result.items()
                if key not in {"gate_result_id"}
            }
        ),
    )
    return str(row["id"])


async def list_gate_results(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_id: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """最近的闸门制品（新到旧）。`result` 原样返回，调用方自己决定展示哪几层。"""
    # `limit` 直接来自查询串：不夹住的话 `?limit=1000000` 会把整张表读进内存。
    limit = max(1, min(int(limit or 20), 200))
    if chapter_id:
        rows = await fetch_all(
            session,
            """
            SELECT id, chapter_id, chapter_no, gate, contract_version,
                   rule_versions, passed, hard_failures, structural_failures,
                   waived_count, unverifiable_count, result, created_at
            FROM gate_results
            WHERE project_id = :pid AND chapter_id = :cid
            ORDER BY created_at DESC LIMIT :limit
            """,
            pid=project_id,
            cid=chapter_id,
            limit=limit,
        )
    else:
        rows = await fetch_all(
            session,
            """
            SELECT id, chapter_id, chapter_no, gate, contract_version,
                   rule_versions, passed, hard_failures, structural_failures,
                   waived_count, unverifiable_count, result, created_at
            FROM gate_results
            WHERE project_id = :pid
            ORDER BY created_at DESC LIMIT :limit
            """,
            pid=project_id,
            limit=limit,
        )
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# 豁免
# ---------------------------------------------------------------------------
async def create_waiver(
    session: AsyncSession,
    project_id: str,
    *,
    gate: str,
    rule_key: str,
    scope: dict[str, Any] | None,
    reason: str,
    user_id: str | None,
    expires_at: str | None = None,
) -> dict[str, Any]:
    if not str(reason or "").strip():
        raise HardValidationFailed("豁免必须写明理由", details={"rule_key": rule_key})
    async with transaction(session):
        row = await fetch_one(
            session,
            """
            INSERT INTO gate_waivers
                (project_id, gate, rule_key, scope, reason, approved_by, expires_at)
            VALUES
                (:pid, :gate, :rule, CAST(:scope AS JSONB), :reason, :uid,
                 CAST(:expires AS TIMESTAMPTZ))
            RETURNING *
            """,
            pid=project_id,
            gate=gate,
            rule=rule_key,
            scope=json_dumps(scope or {}),
            reason=reason.strip(),
            uid=user_id,
            expires=expires_at,
        )
    return row


async def revoke_waiver(
    session: AsyncSession, project_id: str, waiver_id: str
) -> dict[str, Any]:
    async with transaction(session):
        row = await fetch_one(
            session,
            """
            UPDATE gate_waivers SET revoked_at = now()
            WHERE project_id = :pid AND id = :wid AND revoked_at IS NULL
            RETURNING *
            """,
            pid=project_id,
            wid=waiver_id,
        )
    if not row:
        raise NotFound("waiver not found", details={"waiver_id": waiver_id})
    return row


async def list_waivers(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        "SELECT * FROM gate_waivers WHERE project_id = :pid ORDER BY created_at DESC",
        pid=project_id,
    )


def waiver_snapshot(waivers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """定稿记录里只留必要字段：谁、哪条规则、为什么、到期时间。"""
    return [
        {
            "waiver_id": str(row.get("id")),
            "gate": row.get("gate"),
            "rule_key": row.get("rule_key"),
            "scope": row.get("scope") or {},
            "reason": row.get("reason"),
            "approved_by": str(row["approved_by"]) if row.get("approved_by") else None,
            "expires_at": row.get("expires_at").isoformat()
            if hasattr(row.get("expires_at"), "isoformat")
            else row.get("expires_at"),
        }
        for row in waivers
    ]


def new_clause_id(prefix: str = "clause") -> str:
    return f"{prefix}.{uuid.uuid4().hex[:12]}"
