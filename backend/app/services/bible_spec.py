"""Bible 骨架规格与动态 JSON Schema 生成。

职责边界：

* **骨架规格**只声明 Phase 1 要生成的字段名（`BIBLE_BLUEPRINT_SPEC`）。字段的
  类型、枚举、描述一律来自 `app.schemas.bible_v3` 的 Pydantic 模型——规格表里
  再抄一份类型，迟早和模型漂移。
* **Phase 1 Schema** = 各模块骨架字段（+ `not_applicable_modules` / `open_decisions`）。
* **Phase 2 Schema** = 「模型全量可生成字段 − 骨架字段」，只要求模型返回
  业务 ID + 本次要补的字段。

这样在 Pydantic 模型上增删一个字段，两份 Schema 自动跟着变，没有第二处维护点。
"""

from __future__ import annotations

import copy
from functools import lru_cache
from typing import Any, Iterable

from pydantic import BaseModel, create_model

from app.schemas.bible_v3 import (
    BIBLE_MODULES,
    MODULE_ID_FIELD,
    MODULE_MODELS,
    OPTIONAL_MODULES,
    OpenDecision,
)

__all__ = [
    "BIBLE_BLUEPRINT_SPEC",
    "LEGACY_CONTAINER_MODULE",
    "PHASE_EXPANSION",
    "PHASE_SKELETON",
    "SPEC_VERSION",
    "build_blueprint_schema",
    "build_expansion_schema",
    "change_scope",
    "classify_legacy_path",
    "expansion_fields",
    "incremental_model",
    "module_status_of",
    "phase_of_aggregate",
    "skeleton_fields",
    "skeleton_only",
    "validate_spec",
]

PHASE_SKELETON = "skeleton"
PHASE_EXPANSION = "expansion"

SPEC_VERSION = "1.0"

#: Phase 1 骨架字段。与《Story Bible 详细设计方案》§1(2) 一致。
BIBLE_BLUEPRINT_SPEC: dict[str, Any] = {
    "spec_version": SPEC_VERSION,
    "modules": {
        "worlds": [
            "world_id", "name", "world_type", "core_premise",
            "background", "setting", "summary",
        ],
        "rules": ["rule_id", "name", "domain", "statement", "scope", "limitations"],
        "power_systems": [
            "system_id", "name", "category", "core_mechanic",
            "benefits_or_uses", "limitations_and_costs",
        ],
        "characters": [
            "character_id", "name", "role_tier", "gender", "age",
            "public_identity", "core_contrast", "baseline_goal", "narrative_value",
        ],
        "relationships": ["relationship_id", "party_a_id", "party_b_id", "relation_label"],
        "factions": [
            "faction_id", "name", "faction_type", "purpose", "narrative_value",
            "base_location_id",
        ],
        "locations": ["location_id", "name", "location_type", "strategic_value", "connected_location_ids"],
        "items": ["item_id", "name", "item_type", "inherent_properties", "narrative_value"],
        "mysteries": [
            "mystery_id", "title", "question", "truth_summary",
            "reveal_stage", "decision_deadline_chapter",
        ],
    },
}

#: 由后端从其他字段派生、不让模型输出的字段。
_DERIVED_FIELDS: dict[str, frozenset[str]] = {
    # 由 role_tier 推导：core / recurring / background。
    "characters": frozenset({"narrative_anchor"}),
}

#: 即使模型给了默认值、也必须在骨架输出里出现的字段。
#:
#: `BibleWorld` 为了兼容老数据把 `core_premise` / `background` / `setting` /
#: `summary` 的默认值设成 ""/None，Pydantic 因此不会把它们列进 `required`。
#: 但它们是骨架正文的一部分：漏掉就会在页面上留下空框，审计也只能对着一份
#: 「只有 world_id + name」的世界提问题。骨架 Schema 必须显式要求它们。
_REQUIRED_SKELETON_FIELDS: dict[str, frozenset[str]] = {
    "worlds": frozenset({"core_premise", "background", "setting", "summary"}),
}

#: 不属于任何模块、但在 Phase 1 就要模型声明的表级字段。
_BLUEPRINT_TABLE_FIELDS: dict[str, Any] = {
    "not_applicable_modules": {
        "type": "array",
        "items": {"type": "string", "enum": sorted(OPTIONAL_MODULES)},
        "description": "本书确实不需要的模块（例如纯写实题材无 power_systems）",
    },
    "open_decisions": {
        "type": "array",
        "items": OpenDecision.model_json_schema(ref_template="#/$defs/{model}"),
        "description": "留待后续卷册或作者拍板的设定决策",
    },
}


def skeleton_fields(module: str) -> list[str]:
    return list(BIBLE_BLUEPRINT_SPEC["modules"].get(module, []))


def expansion_fields(module: str) -> list[str]:
    """扩写字段 = 模型字段 − 骨架字段 − 内部/派生字段。

    `stage` 一并排除：生命周期只在骨架登记与「调度上场」两个动作里改，
    扩写波次只补细节，不该顺带把 inactive 实体改成 active。
    """
    model = MODULE_MODELS[module]
    skeleton = set(skeleton_fields(module)) | {"stage"}
    derived = _DERIVED_FIELDS.get(module, frozenset())
    return [
        name
        for name in model.model_fields
        if name not in skeleton and name != "field_sources" and name not in derived
    ]


@lru_cache(maxsize=None)
def incremental_model(module: str) -> type[BaseModel]:
    """Phase 2 增量校验模型：ID + 扩写字段，只要求 ID。

    Phase 1 用全量模型校验（骨架字段必填）；Phase 2 用这个模型校验——模型只输出
    ID 和要补的字段，骨架字段由骨架行提供，不该在这里要求。出现的字段仍做完整
    类型/枚举/嵌套校验，额外字段（比如模型重复输出的骨架字段）被忽略。
    """
    model = MODULE_MODELS[module]
    id_field = MODULE_ID_FIELD[module]
    skeleton = set(skeleton_fields(module))
    derived = _DERIVED_FIELDS.get(module, frozenset())
    fields: dict[str, Any] = {}
    for name, field_info in model.model_fields.items():
        if name == "field_sources" or name in derived:
            continue
        if name == id_field:
            fields[name] = (str, ...)
            continue
        if name in skeleton:
            continue
        fields[name] = (field_info.annotation, None)
    return create_model(
        f"{model.__name__}Incremental",
        **fields,
        __config__={"extra": "ignore"},
    )


def _model_schema(module: str, *, include: Iterable[str] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """生成单个实体模型的（属性, $defs）。"""
    model = MODULE_MODELS[module]
    schema = model.model_json_schema(ref_template="#/$defs/{model}")
    defs = schema.get("$defs") or {}
    props = schema.get("properties") or {}
    props.pop("field_sources", None)
    if include is not None:
        keep = set(include) | {"stage"}
        props = {key: value for key, value in props.items() if key in keep}
    body: dict[str, Any] = {"type": "object", "properties": props}
    required = [name for name in (schema.get("required") or []) if name in props]
    if required:
        body["required"] = required
    body["additionalProperties"] = False
    return body, defs


def _merge_defs(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    for name, value in incoming.items():
        # 同名定义理论上不会出现；真出现就保留先到的，避免静默改语义。
        target.setdefault(name, value)


def build_blueprint_schema() -> dict[str, Any]:
    """Phase 1：骨架 JSON Schema。"""
    props: dict[str, Any] = {}
    required: list[str] = []
    defs: dict[str, Any] = {}
    for module in BIBLE_MODULES:
        body, sub = _model_schema(module, include=skeleton_fields(module))
        _merge_defs(defs, sub)
        # 骨架期每个实体都声明生命周期阶段，模型才知道 inactive 是合法答案
        # （可选字段，缺省 active）。
        body["properties"]["stage"] = {
            "type": "string",
            "enum": ["active", "inactive"],
            "default": "active",
            "description": (
                "生命周期阶段。active=已登台或即将登台；"
                "inactive=用户原始创意里已声明、但尚未登场的后期人物 / 备用反派 / 远期势力，"
                "只填已声明字段即可，未声明字段留空，不做完整性要求。"
            ),
        }
        extra_required = _REQUIRED_SKELETON_FIELDS.get(module)
        if extra_required:
            # 这些字段在模型上有默认值，Pydantic 不会列进 required；骨架阶段
            # 必须由模型写出来，所以在这里补上。
            body["required"] = list(
                dict.fromkeys([*(body.get("required") or []), *sorted(extra_required)])
            )
        # `summary` 在模型里是 `str | None`（兼容老数据的 NULL），但生成阶段
        # 不接受 null：一句推介语是骨架的一部分，不是可选项。
        summary_prop = body["properties"].get("summary")
        if module == "worlds" and summary_prop is not None:
            body["properties"]["summary"] = {
                "type": "string",
                "title": summary_prop.get("title", "Summary"),
                "description": summary_prop.get("description", ""),
            }
        props[module] = {"type": "array", "items": body}
        required.append(module)
    for name, spec in _BLUEPRINT_TABLE_FIELDS.items():
        props[name] = copy.deepcopy(spec)
        required.append(name)
    return _finalize(props, required, defs)


def build_expansion_schema(
    modules: Iterable[str], *, creations: dict[str, str] | None = None
) -> dict[str, Any]:
    """Phase 2：增量扩写 JSON Schema，只含 ID + 本次要补的字段。

    `creations` 让扩写波次顺带新增实体：键是输出字段名（如 `new_characters`），
    值是模块名。新增区块要求写全**骨架字段**——已有实体可以只补细节，新实体
    没有骨架行可补，必须一次给全，否则落库时只能得到一行没有身份的壳。
    """
    props: dict[str, Any] = {}
    required: list[str] = []
    defs: dict[str, Any] = {}
    for module in modules:
        if module not in MODULE_MODELS:
            raise KeyError(f"未知 Bible 模块：{module}")
        id_field = MODULE_ID_FIELD[module]
        include = [id_field, *expansion_fields(module)]
        body, sub = _model_schema(module, include=include)
        _merge_defs(defs, sub)
        # 只强制要求 ID：扩写阶段允许某个实体这次先不改。
        body["required"] = [id_field]
        props[module] = {"type": "array", "items": body}
        required.append(module)
    for field_name, module in (creations or {}).items():
        if module not in MODULE_MODELS:
            raise KeyError(f"未知 Bible 模块：{module}")
        body, sub = _model_schema(module, include=None)
        # 派生字段由后端从 role_tier 算，不让模型输出。
        body["properties"].pop("narrative_anchor", None)
        body["required"] = [
            name for name in skeleton_fields(module) if name in body["properties"]
        ]
        _merge_defs(defs, sub)
        props[field_name] = {"type": "array", "items": body}
        required.append(field_name)
    return _finalize(props, required, defs)


def _finalize(props: dict[str, Any], required: list[str], defs: dict[str, Any]) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }
    if defs:
        schema["$defs"] = defs
    return schema


def validate_spec() -> list[str]:
    """启动自检：规格里的字段名必须都存在于模型上。

    Spec 存在数据库表里（可查询），模型在代码里（权威）。两边漂移时这里报错，
    而不是等到生成阶段模型给出一个后端不认识的字段、被静默丢掉。
    """
    problems: list[str] = []
    for module, fields in BIBLE_BLUEPRINT_SPEC["modules"].items():
        model = MODULE_MODELS.get(module)
        if model is None:
            problems.append(f"spec 模块「{module}」在 MODULE_MODELS 里不存在")
            continue
        known = set(model.model_fields)
        for field in fields:
            if field not in known:
                problems.append(f"spec 字段「{module}.{field}」在模型上不存在")
    return problems


# ---------------------------------------------------------------------------
# 阶段判定、字段投影与变更集
# ---------------------------------------------------------------------------
#
# 一段 Bible 有两个阶段：骨架（Phase 1）与扩写（Phase 2）。这个划分不只用来
# 生成——审计要知道「哪些字段这一轮本来就该是空的」，Genesis 要知道「自己只能
# 读骨架」，下游失效要知道「这次改动动了哪一半」。三件事必须共用同一张表，
# 否则「审计说缺、生成说不用写、失效说没变」会同时成立。

#: 旧形状（`BibleAggregate.to_legacy_dict()`）的容器名 -> v3 模块名。
#: 审计看到的、Genesis 读到、作者编辑的都是旧形状，所以阶段判定必须在旧形状上做。
LEGACY_CONTAINER_MODULE: dict[str, str] = {
    "world": "worlds",
    "world_rules": "rules",
    "power_systems": "power_systems",
    "characters": "characters",
    "relationships": "relationships",
    "factions": "factions",
    "locations": "locations",
    "key_items": "items",
    "mystery_registry": "mysteries",
}

#: 旧形状字段名与 v3 字段名不一致的，逐个登记；同名的不用写。
#:
#: 审计看到的是旧形状，所以它报的路径用的是老键名；阶段表用的是 v3 字段名。
#: 少登一个，那个字段就会被判成「认不出」而逃过降级。
_LEGACY_FIELD_ALIAS: dict[str, dict[str, str]] = {
    "world_rules": {"description": "statement", "absolute_limits": "limitations"},
    "key_items": {"origin_lore": "origin"},
    # `to_legacy_dict` 里 `features` 恒为空串（v3 用 stable_features 表达），
    # 审计会照着报「地点特征为空」，归到扩写才不会被当成骨架缺失。
    "locations": {"features": "stable_features"},
    "factions": {
        "nature": "doctrine",
        "influence_scope": "narrative_value",
    },
    "power_systems": {
        "activation_and_rules": "power_source",
        "tiers_or_stages": "tier_system",
    },
    # 口吻在 v3 里收进了 voice_profile 子结构，旧形状还平铺在角色上。
    "characters": {"speech_style": "voice_profile"},
}

#: 派生字段的阶段与 v3 字段名不一致的，显式覆盖。
#:
#: `background` / `setting` / `summary` 已经是骨架字段（各写一件事，见
#: `BIBLE_BLUEPRINT_SPEC`），不再是 `core_premise` 的镜像。
#: `era_and_tech_level` / `macro_environment` 分别由 `era.description` /
#: `environment` 拼出，属于扩写。
_LEGACY_FIELD_PHASE_OVERRIDE: dict[str, dict[str, str]] = {
    "world": {
        "era_and_tech_level": PHASE_EXPANSION,
        "macro_environment": PHASE_EXPANSION,
    },
}

#: 表级字段（不属于任何模块）的阶段。
_TABLE_FIELD_PHASE: dict[str, str] = {
    # Phase 1 让模型声明 `open_decisions`，旧形状把它投影成 unresolved_items。
    "unresolved_items": PHASE_SKELETON,
    # 常识基线只有扩写才写。
    "common_knowledge_baseline": PHASE_EXPANSION,
}


def _has_content(value: Any) -> bool:
    """这个字段算不算「写了东西」。

    空串、空列表、空字典、None 都算没写。数字 0 算写了——`tier_level=0`
    是有意义的一层，不是空值。
    """
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, (list, tuple, set)):
        return any(_has_content(item) for item in value)
    if isinstance(value, dict):
        return any(_has_content(item) for item in value.values())
    if isinstance(value, BaseModel):
        return any(_has_content(getattr(value, name)) for name in value.model_fields)
    return True


#: 骨架期会被顺带写上的**镜像**扩写字段：它们只是骨架字段的副本，不能当成
#: 「扩写跑过了」的证据。
#:
#: 实测一份纯骨架只会命中这几个槽位（`doctrine` 抄 `purpose`），真正跑完扩写则是
#: 九十多个槽位有内容。把它们排除掉，判据就变成「有没有任何一处真的补了细节」——
#: 既不因为多抄一个副本就翻面，也不会把只跑了一波的稿子当成纯骨架。
#:
#: worlds 的 `summary` 曾经是 `core_premise` 的副本，现在它是独立的骨架字段，
#: 因此不再登记在这里。世界四段任何一段相同都会被 `_skeleton_problems` 拦下。
_MIRROR_EXPANSION_FIELDS: dict[str, frozenset[str]] = {
    # `doctrine` 在骨架期会由 `purpose` 顶替，不能当成「扩写跑过了」的证据。
    # worlds 的 summary 已经是骨架字段，不再登记在这里。
    "factions": frozenset({"doctrine"}),  # = purpose 的副本
}


def module_status_of(module: str, entities: Any) -> str:
    """单个模块落库时该记的状态：`expanded` / `blueprint` / `not_applicable`。

    这是 `module_status` 列唯一的合法来源。以前信封保存时无条件写 `expanded`，
    于是一份纯骨架的九张表全说「已扩写」：`_settle_lifecycle` 据此把阶段判成
    `expanded`，界面上「补齐剩余扩写」也永远不出现。状态必须跟着内容走。
    """
    items = list(entities or [])
    if not items:
        return "not_applicable" if module in OPTIONAL_MODULES else "blueprint"
    mirror = _MIRROR_EXPANSION_FIELDS.get(module, frozenset())
    fields = [name for name in expansion_fields(module) if name not in mirror]
    for entity in items:
        for name in fields:
            if _has_content(getattr(entity, name, None)):
                return "expanded"
    return "blueprint"


def phase_of_aggregate(bible: Any) -> str:
    """这份 Bible 现在是骨架还是已扩写 —— 只看**扩写字段**有没有真实内容。

    刻意不看 `module_status`：`save_envelope(replace=True)` 曾经把每个模块都写成
    `expanded`，所以那张表在骨架上也说「全扩写完了」。内容不会撒谎。
    """
    if bible is None:
        return PHASE_SKELETON
    for module in BIBLE_MODULES:
        mirror = _MIRROR_EXPANSION_FIELDS.get(module, frozenset())
        fields = [name for name in expansion_fields(module) if name not in mirror]
        for entity in getattr(bible, module, None) or []:
            for name in fields:
                if _has_content(getattr(entity, name, None)):
                    return PHASE_EXPANSION
    if _has_content(getattr(bible, "common_knowledge_baseline", None)):
        return PHASE_EXPANSION
    return PHASE_SKELETON


def classify_legacy_path(path: str) -> str | None:
    """把审计给出的字段路径归到骨架 / 扩写。

    审计提示词允许两种定位写法（`characters[0].appearance` 与
    `characters.char_support_01.initial_abilities_or_skills`），所以不能假设
    「第二段就是字段名」——沿着点号找第一个**模型认识的字段名**，那才是字段；
    在它之前的是实体定位（下标或业务 ID）。

    认不出来就返回 `None`——调用方据此**保持原判**。宁可直接拦下一条含混的
    路径，也不能因为分类失败把真冲突降级成建议。
    """
    segments = [part.split("[", 1)[0].strip() for part in (path or "").split(".")]
    segments = [part for part in segments if part]
    if not segments:
        return None

    container = segments[0]
    rest = segments[1:]

    # 旧形状把规则挂在 `world.world_rules` 下面；v3 里它是独立模块。
    if container == "world" and rest and rest[0] == "world_rules":
        container = "world_rules"
        rest = rest[1:]

    if not rest:
        # 只写到容器（`characters` / `common_knowledge_baseline`）：表级字段能判，
        # 模块级说不清是哪个字段，不猜。
        return _TABLE_FIELD_PHASE.get(container)

    override = _LEGACY_FIELD_PHASE_OVERRIDE.get(container, {}).get(rest[0])
    if override:
        return override

    module = LEGACY_CONTAINER_MODULE.get(container)
    if module is None:
        return None
    alias = _LEGACY_FIELD_ALIAS.get(container, {})
    skeleton = set(skeleton_fields(module))
    expansion = set(expansion_fields(module))
    for segment in rest:
        name = alias.get(segment, segment)
        if name in skeleton:
            return PHASE_SKELETON
        if name in expansion:
            return PHASE_EXPANSION
    return None


#: 旧形状里各容器必须保留的骨架键（白名单投影用）。
#:
#: 用白名单而不是黑名单：模型上新增一个扩写字段时，黑名单会静默把它漏给
#: Genesis，白名单不会。
_LEGACY_SKELETON_KEYS: dict[str, tuple[str, ...]] = {
    "world": (
        "world_id", "name", "world_type", "core_premise",
        "background", "setting", "summary",
    ),
    "power_systems": (
        "system_id", "name", "category", "core_mechanic",
        "benefits_or_uses", "limitations_and_costs",
    ),
    "characters": (
        "character_id", "name", "role_tier", "gender", "age",
        "public_identity", "core_contrast", "baseline_goal", "narrative_value",
    ),
    "relationships": (
        "relationship_id", "character_ids", "party_a_id", "party_b_id", "relation_label",
    ),
    "factions": (
        "faction_id", "name", "faction_type", "purpose", "narrative_value",
        "base_location_id",
    ),
    "locations": ("location_id", "name", "location_type", "strategic_value", "connected_location_ids"),
    "key_items": (
        "item_id", "name", "item_type", "inherent_properties", "narrative_value",
    ),
    "mystery_registry": (
        "mystery_id", "title", "question", "truth_summary",
        "reveal_stage", "decision_deadline_chapter",
    ),
}

#: 旧形状把规则挂在 `world.world_rules` 下（v3 里是独立的 rules 模块）。
_WORLD_RULES_SKELETON_KEYS: tuple[str, ...] = (
    "rule_id", "name", "description", "domain", "scope", "absolute_limits",
)


def _project_items(items: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    return [
        # `stage` 不在骨架白名单里，但它不是扩写字段：Genesis 必须知道谁还没登台，
        # 否则会把 inactive 的后备人物当成在场角色写进 character_states。
        {**{key: item[key] for key in keys if key in item}, **_stage_of(item)}
        for item in items
        if isinstance(item, dict)
    ]


def _stage_of(item: dict[str, Any]) -> dict[str, Any]:
    return {"stage": item["stage"]} if item.get("stage") else {}


def skeleton_only(data: dict[str, Any] | None) -> dict[str, Any]:
    """把旧形状的 Bible 投影成「只有骨架字段」的版本。

    Genesis 在流水线上先于扩写，它从来不可能依赖扩写字段——但前提是没人把
    一份已扩写的 Bible 塞给它。这个投影就是那道前提：**服务端**裁剪，不看
    客户端传了什么。

    `background` / `setting` / `summary` 现在都是骨架字段，原样保留，不再
    重算成 `core_premise`——它们各自回答不同问题，重算只会制造四段回声。
    """
    if not isinstance(data, dict):
        return {}
    pruned: dict[str, Any] = {"bible_version": data.get("bible_version") or "2.0"}
    for container, keys in _LEGACY_SKELETON_KEYS.items():
        raw = data.get(container)
        if isinstance(raw, dict):
            pruned[container] = {key: raw[key] for key in keys if key in raw}
        elif isinstance(raw, list):
            pruned[container] = _project_items(raw, keys)

    world = pruned.get("world")
    if isinstance(world, dict):
        source_world = data.get("world")
        if isinstance(source_world, dict):
            world["world_rules"] = _project_items(
                source_world.get("world_rules"), _WORLD_RULES_SKELETON_KEYS
            )

    unresolved = data.get("unresolved_items")
    if isinstance(unresolved, list):
        pruned["unresolved_items"] = unresolved
    return pruned


def _flatten_legacy(data: dict[str, Any] | None) -> dict[tuple[str, str, str], Any]:
    """旧形状 -> `{(容器, 实体ID, 字段): 值}`，用于逐字段比较。

    实体用业务 ID 而不是下标定位：重排一次实体顺序不该被算成「全变了」。
    """
    flat: dict[tuple[str, str, str], Any] = {}
    if not isinstance(data, dict):
        return flat
    for container, value in data.items():
        if container in _TABLE_FIELD_PHASE:
            flat[(container, "", "")] = value
            continue
        if not isinstance(value, list):
            if isinstance(value, dict):
                for field, field_value in value.items():
                    if field == "world_rules" and isinstance(field_value, list):
                        for item in field_value:
                            if isinstance(item, dict):
                                key = str(item.get("rule_id") or "")
                                for name, cell in item.items():
                                    flat[("world_rules", key, name)] = cell
                        continue
                    flat[(container, "", field)] = field_value
            continue
        for item in value:
            if not isinstance(item, dict):
                continue
            module = LEGACY_CONTAINER_MODULE.get(container)
            id_field = MODULE_ID_FIELD.get(module or "", "")
            entity_id = str(item.get(id_field) or "") if id_field else ""
            for field, cell in item.items():
                flat[(container, entity_id, field)] = cell
    return flat


def change_scope(
    previous: dict[str, Any] | None, current: dict[str, Any] | None
) -> set[str]:
    """两版旧形状 Bible 之间，哪些阶段发生了实质变化。

    返回 `{"skeleton", "expansion"}` 的子集；空集合表示没有变化（或只改了
    认不出的字段）。调用方据此决定下游要不要重新校验：

    * 动了骨架 -> Genesis 必须重新校验（Genesis 只读骨架）；
    * 只动扩写 -> Genesis 不动，扩写之后的东西才需要跟着看。
    """
    before = _flatten_legacy(previous)
    after = _flatten_legacy(current)
    scopes: set[str] = set()
    for key in before.keys() | after.keys():
        if before.get(key) == after.get(key):
            continue
        container, _, field = key
        if container in _TABLE_FIELD_PHASE:
            phase = _TABLE_FIELD_PHASE[container]
        elif field:
            phase = classify_legacy_path(f"{container}.{field}")
        else:
            phase = None
        # 认不出的字段按骨架处理：宁可让下游多校验一次，也不要漏掉一次
        # 真实的世界观改动。
        scopes.add(phase or PHASE_SKELETON)
    return scopes
