"""字段值形状契约：这个字段「写成什么样才装得下」。

`field_dictionary.FIELD_DICTIONARY` 回答的是「能不能写这个字段」，
本模块回答的是「值要满足什么形状」。两件事都必须在**三个位置**各查一次：

1. **模型边界**（`director._normalize_items`）：让选项一生成就是能落库的形状，
   而不是等作者点「确认推进此步」才报错；
2. **提交边界**（`state.service._validate_draft`）：修复前已经落库、此刻正摆在
   作者眼前的旧选项，不能因为服务端升级就变成不可提交；
3. **投影器**（`state.projector.project_item`）：最后一道网。形状不合法时抛
   `HardValidationFailed`（422 + 中文说明），而不是让 asyncpg 抛
   `invalid input syntax` / `value too long` 被包成 DBAPIError → 500。

**只写列真的有限制的字段**：`VARCHAR(n)`、带 `CHECK` 的 `SMALLINT`、`NUMERIC(p,s)`。
`TEXT` 列不设长度上限——凭空编一个上限，等于把设计者的口味当契约。量纲（0~1 与
0~100）已经在 `common.coerce_progress` 里处理，这里不重复。

已知的列限制来自 `docs/schema.sql` 与 `information_schema`，改动 schema 时同步这里；
`tests/test_value_shape.py` 用真库的列定义反查，防止两边漂移。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.services.common import number_or_none

logger = logging.getLogger("novelcore")

#: 值本身就是文本、且列是 `VARCHAR(n)` 的字段 → 字符上限。
#:
#: 表里只有文档词表（`field_dictionary.FIELD_DICTIONARY`）的字段有列限制；
#: `emotion` / `stance` 是 0016 之前的旧字段，登记在这里是因为**旧明细还要重放**
#: ——重放走的是同一个投影器，值仍然要装进那两列。新写入不会再用它们。
SCALAR_TEXT_LIMITS: dict[tuple[str, str], int] = {
    # characters.emotion VARCHAR(30)（旧字段；新口径是 current_emotion JSONB）
    ("character", "emotion"): 30,
    # character_relationships.stance VARCHAR(30)（旧字段；文档只留 relation_type）
    ("relationship", "stance"): 30,
    # character_relationships.relation_type VARCHAR(30)
    ("relationship", "relation_type"): 30,
}

#: 值必须是对象、且对象里某些键落到 `VARCHAR(n)` 列 → 键 → 字符上限。
OBJECT_TEXT_LIMITS: dict[tuple[str, str], dict[str, int]] = {
    # timeline_events.story_time / location_name VARCHAR(100)
    ("timeline", "add_event"): {"story_time": 100, "location_name": 100},
    # character_knowledge.fact_key VARCHAR(100)
    ("knowledge", "add"): {"fact_key": 100},
}

#: 值是整数、且列是 `SMALLINT`（可能带 CHECK）→ 取值范围。
SCALAR_INT_RANGES: dict[tuple[str, str], tuple[int, int]] = {
    # character_relationships.affinity SMALLINT CHECK (BETWEEN -100 AND 100)
    ("relationship", "affinity"): (-100, 100),
    # character_relationships.trust SMALLINT CHECK (BETWEEN -100 AND 100)
    # 旧字段：文档把信任并进了 affinity，但旧明细重放仍要落这一列。
    ("relationship", "trust"): (-100, 100),
}

#: 值必须是对象、且对象里某些键落到带 CHECK 的整数列 → 键 → 取值范围。
#: 与 `OBJECT_TEXT_LIMITS` 同构，只是约束是范围而不是长度。
OBJECT_INT_RANGES: dict[tuple[str, str], dict[str, tuple[int, int]]] = {
    # truth_fragments.revealed_level SMALLINT CHECK (0..2)
    ("truth_fragment", "reveal"): {"level": (0, 2)},
    # character_goals.priority SMALLINT CHECK (1..5)
    ("character_goal", "add"): {"priority": (1, 5)},
    ("character_goal", "update"): {"priority": (1, 5)},
}

#: 值必须是字符串列表（TEXT[] 或字符串标签数组）的字段。
#: 模型常见的文本标量（"冷静、机智"）、JSON 字符串（'["冷静"]'）或对象包裹，
#: 都会由通用的 `coerce_string_array` 自动收敛为标准的 `list[str]`。
STRING_ARRAY_FIELDS: set[tuple[str, str]] = {
    # characters.traits TEXT[]
    ("character", "traits"),
}

#: 面向作者的字段名。报错直接出现在导演台上，不能只丢英文 key。
_FIELD_LABEL: dict[str, str] = {
    "character.emotion": "角色情绪",
    "character.traits": "角色人设特征",
    "relationship.stance": "关系立场",
    "relationship.relation_type": "关系类型",
    "relationship.affinity": "关系好感度",
    "relationship.trust": "关系信任度",
    "timeline.add_event": "时间线事件",
    "knowledge.add": "角色已知事实",
    "truth_fragment.reveal": "真相碎片揭示",
    "character_goal.add": "人物目标",
    "character_goal.update": "人物目标",
}


def _label(entity_type: str, field: str) -> str:
    return _FIELD_LABEL.get(f"{entity_type}.{field}", f"{entity_type}.{field}")


def _truncate(text: str, limit: int) -> str:
    """按字符截断（中文按 1 个字符算，与 `VARCHAR(n)` 的语义一致）。"""
    if len(text) <= limit:
        return text
    keep = max(1, limit - 1)
    return text[:keep] + "…"


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def coerce_string_array(value: Any, *, item_limit: int = 50) -> list[str]:
    """通用字符串数组归一化器：将任意形式的模型输出安全收敛为 list[str]。

    模型常见的输出形态及转换效果：
    - None / "" -> []
    - ["冷静", "果断"] -> ["冷静", "果断"]
    - "冷静、谋定而后动" -> ["冷静", "谋定而后动"]
    - "冷静, 敏锐; 果敢" -> ["冷静", "敏锐", "果敢"]
    - "冷静" -> ["冷静"]
    - '["冷静", "敏锐"]' -> ["冷静", "敏锐"]
    - {"trait": "冷静"} -> ["冷静"]
    - {"traits": ["冷静", "果断"]} -> ["冷静", "果断"]
    """
    if value is None:
        return []

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        # 1. 尝试 JSON 解析（针对模型输出 '["a", "b"]' 的情况）
        if (raw.startswith("[") and raw.endswith("]")) or (raw.startswith("{") and raw.endswith("}")):
            try:
                parsed = json.loads(raw)
                return coerce_string_array(parsed, item_limit=item_limit)
            except (ValueError, TypeError):
                pass
        # 2. 通用标点/换行/空白分割（中英文逗号、顿号、分号、竖线、斜杠）
        parts = re.split(r"[,，、;；/|\n\r]+", raw)
        result: list[str] = []
        for p in parts:
            item = p.strip().strip("\"'“”‘’")
            if item:
                result.append(_truncate(item, item_limit))
        return result if result else [_truncate(raw, item_limit)]

    if isinstance(value, (list, tuple, set)):
        result = []
        for elem in value:
            if isinstance(elem, str):
                cleaned = elem.strip().strip("\"'“”‘’")
                if cleaned:
                    result.append(_truncate(cleaned, item_limit))
            elif isinstance(elem, dict):
                for v in elem.values():
                    if isinstance(v, (str, int, float)) and str(v).strip():
                        result.append(_truncate(str(v).strip(), item_limit))
                    elif isinstance(v, (list, tuple)):
                        result.extend(coerce_string_array(v, item_limit=item_limit))
            elif elem is not None:
                cleaned = str(elem).strip()
                if cleaned:
                    result.append(_truncate(cleaned, item_limit))
        return result

    if isinstance(value, dict):
        for k in ("items", "traits", "tags", "values", "list"):
            if k in value:
                return coerce_string_array(value[k], item_limit=item_limit)
        result = []
        for v in value.values():
            if isinstance(v, (str, int, float)) and str(v).strip():
                result.append(_truncate(str(v).strip(), item_limit))
            elif isinstance(v, (list, tuple)):
                result.extend(coerce_string_array(v, item_limit=item_limit))
        return result

    return [_truncate(str(value).strip(), item_limit)]


def coerce_value(
    entity_type: str,
    field: str,
    value: Any,
) -> tuple[Any, list[dict[str, Any]]]:
    """把值收敛到列装得下的形状。

    返回 `(收敛后的值, 无法收敛的问题)`。问题列表非空表示这一项必须拒绝——
    修不动的形状（例如 `trust` 给了一句「高」）不能猜一个数字写进去。
    """
    problems: list[dict[str, Any]] = []

    if (entity_type, field) in STRING_ARRAY_FIELDS:
        coerced = coerce_string_array(value)
        return coerced, problems

    limit = SCALAR_TEXT_LIMITS.get((entity_type, field))
    if limit is not None:
        text = _clean_text(value)
        clipped = _truncate(text, limit)
        if clipped != text:
            logger.info(
                "value_shape: %s.%s 超长 %s>%s，已截断",
                entity_type,
                field,
                len(text),
                limit,
            )
        return clipped, problems

    nested = OBJECT_TEXT_LIMITS.get((entity_type, field))
    if nested and isinstance(value, dict):
        cleaned = dict(value)
        for key, key_limit in nested.items():
            if isinstance(cleaned.get(key), str):
                original = cleaned[key]
                cleaned[key] = _truncate(_clean_text(original), key_limit)
                if cleaned[key] != original:
                    logger.info(
                        "value_shape: %s.%s.%s 超长，已截断",
                        entity_type,
                        field,
                        key,
                    )
        return cleaned, problems

    bounds = SCALAR_INT_RANGES.get((entity_type, field))
    if bounds is not None:
        number = number_or_none(value)
        if number is None:
            problems.append(
                {
                    "rule": "value_shape",
                    "entity_type": entity_type,
                    "field": field,
                    "message": f"{_label(entity_type, field)}必须是整数",
                    "value": str(value)[:80],
                }
            )
            return value, problems
        rounded = round(number)
        low, high = bounds
        if rounded < low or rounded > high:
            logger.info(
                "value_shape: %s.%s=%s 越界，收敛到 [%s, %s]",
                entity_type,
                field,
                rounded,
                low,
                high,
            )
            rounded = max(low, min(high, rounded))
        return rounded, problems

    nested_ints = OBJECT_INT_RANGES.get((entity_type, field))
    if nested_ints and isinstance(value, dict):
        cleaned = dict(value)
        for key, (low, high) in nested_ints.items():
            if key not in cleaned:
                continue
            number = number_or_none(cleaned[key])
            if number is None:
                problems.append(
                    {
                        "rule": "value_shape",
                        "entity_type": entity_type,
                        "field": field,
                        "message": f"{_label(entity_type, field)}的 {key} 必须是整数",
                        "value": str(cleaned[key])[:80],
                    }
                )
                continue
            rounded = max(low, min(high, round(number)))
            if rounded != number:
                logger.info(
                    "value_shape: %s.%s.%s=%s 收敛到 %s",
                    entity_type,
                    field,
                    key,
                    number,
                    rounded,
                )
            cleaned[key] = rounded
        return cleaned, problems

    return value, problems


def shape_hint(entity_type: str, field: str) -> str | None:
    """给 prompt 用的一行约束；没有列限制的字段返回 None。"""
    if (entity_type, field) in STRING_ARRAY_FIELDS:
        return f"{_label(entity_type, field)}是标签列表（如 [\"词1\", \"词2\"]）"
    limit = SCALAR_TEXT_LIMITS.get((entity_type, field))
    if limit is not None:
        return f"{_label(entity_type, field)}不超过 {limit} 字"
    bounds = SCALAR_INT_RANGES.get((entity_type, field))
    if bounds is not None:
        low, high = bounds
        return f"{_label(entity_type, field)}是整数，取值 {low}~{high}"
    nested = OBJECT_TEXT_LIMITS.get((entity_type, field))
    if nested:
        parts = "、".join(f"{key} ≤ {limit} 字" for key, limit in nested.items())
        return f"{_label(entity_type, field)}：{parts}"
    nested_ints = OBJECT_INT_RANGES.get((entity_type, field))
    if nested_ints:
        parts = "、".join(
            f"{key} 取值 {low}~{high}" for key, (low, high) in nested_ints.items()
        )
        return f"{_label(entity_type, field)}：{parts}（整数）"
    return None


def shape_hints() -> list[str]:
    """prompt 里的完整约束清单（只列有列限制的字段）。"""
    hints: list[str] = []
    for entity_type, field in sorted(
        set(SCALAR_TEXT_LIMITS)
        | set(OBJECT_TEXT_LIMITS)
        | set(SCALAR_INT_RANGES)
        | set(OBJECT_INT_RANGES)
        | set(STRING_ARRAY_FIELDS)
    ):
        hint = shape_hint(entity_type, field)
        if hint:
            hints.append(hint)
    return hints
