"""枚举字段的取值白名单与归一化。

`characters.status`、`plot_threads.state` 这些列在 Postgres 里是原生枚举，值必须
精确命中成员。模型很爱写「人话」——`"Early-Appearance (提前登场)"`、`"存活"`、
`"已死亡"`——直接 UPDATE 会抛
`invalid input value for enum character_status: ...`，最终表现为作者点
「确认推进此步」时 500（2026-10-30）。

这里集中回答三个问题，避免散落在各处的字符串比较：
1. 哪些字段是枚举（`ENUM_FIELDS`）；
2. 合法取值是什么（同一份 tuple 既给校验用，也给 prompt 用）；
3. 常见中文/口语写法该映射到哪个值（`_SYNONYMS`）。

**只归一化语义明确的同义词**。像「提前登场」这种叙事决定根本不是 status，
宁可拒绝（`HardValidationFailed` → 422 + 合法取值列表），也不猜一个值写进去。
"""

from __future__ import annotations

import re
from typing import Any

from app.core.errors import HardValidationFailed

CHARACTER_STATUS = ("alive", "dead", "missing", "unknown")
THREAD_STATE = ("open", "advancing", "climax", "closed", "abandoned")
THREAD_TYPE = ("main", "sub", "romance", "mystery", "growth")
GOAL_STATUS = ("pending", "active", "achieved", "failed", "abandoned")

#: (entity_type, field) → 合法取值。顺序即 prompt 展示顺序。
ENUM_FIELDS: dict[tuple[str, str], tuple[str, ...]] = {
    ("character", "status"): CHARACTER_STATUS,
    ("thread", "state"): THREAD_STATE,
    ("thread", "type"): THREAD_TYPE,
    ("goal", "status"): GOAL_STATUS,
}

#: 中文/口语同义词 → 枚举值。按 key 精确匹配 `entity.field`。
_SYNONYMS: dict[str, dict[str, str]] = {
    "character.status": {
        "存活": "alive",
        "活着": "alive",
        "生还": "alive",
        "健在": "alive",
        "死亡": "dead",
        "已死": "dead",
        "阵亡": "dead",
        "失踪": "missing",
        "失联": "missing",
        "下落不明": "missing",
        "未知": "unknown",
        "不明": "unknown",
    },
    "thread.state": {
        "开启": "open",
        "进行中": "advancing",
        "推进中": "advancing",
        "高潮": "climax",
        "已收束": "closed",
        "收束": "closed",
        "已结束": "closed",
        "废弃": "abandoned",
        "搁置": "abandoned",
    },
    "thread.type": {
        "主线": "main",
        "支线": "sub",
        "感情线": "romance",
        "悬疑线": "mystery",
        "成长线": "growth",
    },
    "goal.status": {
        "待定": "pending",
        "未开始": "pending",
        "进行中": "active",
        "推进中": "active",
        "已达成": "achieved",
        "达成": "achieved",
        "已完成": "achieved",
        "失败": "failed",
        "未达成": "failed",
        "已放弃": "abandoned",
        "放弃": "abandoned",
    },
}

_PARENTHETICAL = re.compile(r"[（(][^）)]*[）)]")

#: 面向作者的显示名：报错信息会直接出现在导演台上，不能只丢英文枚举值。
_FIELD_LABEL: dict[str, str] = {
    "character.status": "角色状态",
    "thread.state": "线索状态",
    "thread.type": "线索类型",
    "goal.status": "目标状态",
}

_VALUE_LABEL: dict[str, dict[str, str]] = {
    "character.status": {
        "alive": "存活",
        "dead": "死亡",
        "missing": "失踪",
        "unknown": "未知",
    },
    "thread.state": {
        "open": "开启",
        "advancing": "推进中",
        "climax": "高潮",
        "closed": "已收束",
        "abandoned": "已废弃",
    },
    "thread.type": {
        "main": "主线",
        "sub": "支线",
        "romance": "感情线",
        "mystery": "悬疑线",
        "growth": "成长线",
    },
    "goal.status": {
        "pending": "待定",
        "active": "进行中",
        "achieved": "已达成",
        "failed": "失败",
        "abandoned": "已放弃",
    },
}



def _key(entity_type: str, field: str) -> str:
    return f"{entity_type}.{field}"


def _canonical(value: Any) -> str:
    """`"Early-Appearance (提前登场)"` → `"early_appearance"`。"""
    text = _PARENTHETICAL.sub(" ", str(value or ""))
    return re.sub(r"[\s\-]+", "_", text.strip().lower()).strip("_")


def normalize_enum(entity_type: str, field: str, value: Any) -> Any:
    """把枚举字段的取值归一成合法成员；非枚举字段原样返回。

    无法归一化时抛 `HardValidationFailed`（422），绝不把原始字符串塞进 UPDATE。
    """
    allowed = ENUM_FIELDS.get((entity_type, field))
    if allowed is None:
        return value

    raw = str(value or "").strip()
    canonical = _canonical(raw)
    if canonical in allowed:
        return canonical

    for label, target in _SYNONYMS.get(_key(entity_type, field), {}).items():
        if label in raw:
            return target

    key = _key(entity_type, field)
    labels = _VALUE_LABEL.get(key, {})
    readable = " / ".join(f"{labels.get(v, v)}" for v in allowed)
    raise HardValidationFailed(
        f"{_FIELD_LABEL.get(key, key)}「{raw}」不是合法取值，只能取：{readable}",
        details={
            "entity_type": entity_type,
            "field": field,
            "value": raw,
            "allowed": list(allowed),
        },
    )


def enum_item_errors(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """批量检查 delta items 的枚举取值，返回可直接落 `filter_reason` 的问题列表。

    选项生成阶段就用它把不可提交的选项挡在作者视野之外——否则作者选中之后
    才发现「这一步推不动」。
    """
    problems: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        entity_type = str(item.get("entity_type") or "")
        field = str(item.get("field") or "")
        if (entity_type, field) not in ENUM_FIELDS:
            continue
        try:
            normalize_enum(entity_type, field, item.get("to_value"))
        except HardValidationFailed as exc:
            problems.append(
                {
                    "rule": "enum_value",
                    "entity_type": entity_type,
                    "field": field,
                    "seq": item.get("seq"),
                    "message": str(exc),
                    "allowed": list(ENUM_FIELDS[(entity_type, field)]),
                }
            )
    return problems


def enum_value_hint() -> str:
    """给 prompt 用的一行提示：`character.status=alive|dead|missing|unknown`。"""
    parts = [
        f"{entity_type}.{field}={'|'.join(values)}"
        for (entity_type, field), values in sorted(ENUM_FIELDS.items())
    ]
    return "；".join(parts)
