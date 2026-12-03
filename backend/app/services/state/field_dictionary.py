"""Single field dictionary for DeltaItem validation and Projector dispatch.

词表只有一份：**《产品系统设计文档 v2.0》§6.7 / `docs/schema-v2.sql` 的
`validate_delta_item_field`**。这一份同时决定三件事：

1. 模型看到什么（`director_context._field_hint()` 直接由它拼 prompt）；
2. 模型给的明细能不能落地（`director._normalize_items` 按它过滤）；
3. 投影器认不认（`projector.project_item` 的每个分支都在这张表里）。

**为什么还要留 `LEGACY_FIELDS`**：`delta_items` 是 append-only 的事实账本，
改词表不等于改历史。库里已经有一批 `emotion` / `current_goal` / `power_state` /
`trust` / `stance` / `secrets` / `world.danger` / `goal.progress` 的明细，重放
它们必须照旧投影到原来的列（`characters.emotion` 是 `VARCHAR(30)`、
`current_emotion` 是 `JSONB`，同名替换会连值都搬不过去）。同时，升级前已经
生成、此刻正摆在作者眼前的选项也带着旧字段名，直接拒掉等于让作者「看着一个
点不动的按钮」。

所以：**新写入只用文档词表，旧字段只做兼容读取**。两边在 `is_allowed_field`
里用一个参数区分，而不是靠两份词表各说各话——那正是这次要消掉的东西。
"""

from __future__ import annotations

#: 文档 §6.7 的字段表。带 `.` 的是前缀（`plugin_data.*` / `plugin_state.*`），
#: 由 `FIELD_PREFIXES` 单独表达，不在这里逐个列举。
FIELD_DICTIONARY: dict[str, set[str]] = {
    "character": {
        "status",
        "core_desire",
        "core_fear",
        "flaw",
        "current_emotion",
        "arc",
        "traits",
        "speech_style",
    },
    "relationship": {"affinity", "relation_type"},
    "knowledge": {"add", "remove"},
    "item_holding": {"gain", "lose", "use", "destroy", "transfer"},
    "thread": {"state", "progress"},
    "foreshadow": {"plant", "reinforce", "reveal", "close", "abandon"},
    "timeline": {"add_event"},
    "truth_fragment": {"reveal"},
    "world": {"rule_exception"},
    "goal": {"structural_progress", "status"},
    # 人物目标栈（演员层心智状态，文档 §6.10）：不是 goals 叙事目标树的子节点，
    # 而是「这个人物此刻想要什么」。add 用 to_value.character_id 指定归属人物，
    # achieve / abandon / update 用 entity_id 指向已有条目。
    "character_goal": {"add", "achieve", "abandon", "update"},
}

#: 命名空间式字段：`plugin_data.echo_level` 这种。前缀本身不是合法字段，
#: 必须带后缀——`plugin_data` 单独出现时投影器不知道该合并哪一把键。
FIELD_PREFIXES: dict[str, tuple[str, ...]] = {
    "character": ("plugin_data.",),
    "world": ("plugin_state.",),
}

#: 0016 之前写入的字段名。只用于**读**：重放旧明细、提交升级前已生成的选项。
#: 每一条都注明了它投影到哪一列，以及为什么不能直接改名。
LEGACY_FIELDS: dict[str, dict[str, str]] = {
    "character": {
        # characters.emotion VARCHAR(30)；文档把它换成了 current_emotion JSONB
        # （{label, intensity, cause}），类型都不同，改名搬不动值。
        "emotion": "characters.emotion",
        # 文档用 character_goal 目标栈取代了单值 current_goal。
        "current_goal": "characters.current_goal",
        # 角色级插件状态，文档口径是 plugin_data.*。
        "power_state": "characters.power_state",
    },
    "relationship": {
        "trust": "character_relationships.trust",
        "stance": "character_relationships.stance",
        "secrets": "character_relationships.secrets",
    },
    "world": {
        "danger": "world_runtime_state.plugin_state->danger_index",
        # 整体合并 plugin_state（不带后缀），文档口径是 plugin_state.*。
        "plugin_state": "world_runtime_state.plugin_state",
    },
    "goal": {
        "progress": "goals.progress",
    },
}

# entity types whose item entity_id points at an existing row.
# This is the single source of truth: StateService derives its ownership lookup
# from this map, and ActionContract validation resolves target tables through it
# (see state/rules.py). Add an entity type here once and both follow.
ENTITY_TABLE = {
    "character": "characters",
    "relationship": "character_relationships",
    "knowledge": "characters",  # entity_id is the character id
    "item_holding": "item_holdings",
    "thread": "plot_threads",
    "foreshadow": "foreshadows",
    "truth_fragment": "truth_fragments",
    "timeline": "timeline_events",
    "world": "world_runtime_state",  # singleton per project: keyed by project_id
    "goal": "goals",
    "character_goal": "character_goals",
}

# entity types addressed by project_id instead of their own primary key
PROJECT_KEYED_ENTITIES = {"world"}

# fields that may be applied without an existing entity_id
CREATION_FIELDS = {
    ("timeline", "add_event"),
    ("knowledge", "add"),
    # 目标行还不存在，归属人物写在 to_value.character_id 里。
    ("character_goal", "add"),
}


def is_allowed_field(entity_type: str, field: str, *, legacy: bool = False) -> bool:
    """这个字段能不能写进这个实体类型。

    `legacy=True` 时放行 0016 之前的旧字段名——只有「读旧账」和「提交升级前
    已生成的选项」两个入口该用它，模型边界必须用默认值。
    """
    allowed = FIELD_DICTIONARY.get(entity_type)
    if allowed is None:
        return False
    if field in allowed:
        return True
    if any(field.startswith(prefix) and len(field) > len(prefix)
           for prefix in FIELD_PREFIXES.get(entity_type, ())):
        return True
    return bool(legacy and field in LEGACY_FIELDS.get(entity_type, {}))


def validate_shape(entity_type: str, field: str, *, legacy: bool = False) -> None:
    if entity_type not in FIELD_DICTIONARY:
        raise ValueError(f"unknown entity_type: {entity_type}")
    if is_allowed_field(entity_type, field, legacy=legacy):
        return
    raise ValueError(f"field {field!r} is not allowed for entity_type {entity_type!r}")
