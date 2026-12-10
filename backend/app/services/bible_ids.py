"""Bible 实体 ID 的命名约定与归一化。

为什么要有这一层：ID 是跨文档的主键（Bible ↔ Genesis ↔ 契约 ↔ 运行时状态），
而模型会按自己的习惯造前缀。实测同一本书重跑开局包时，主角的 ID 从
`char_xuwen` 变成了 `ch_xuwen`——同一个角色换了主键，指向旧 ID 的已确认
架构就成了悬空引用，而且没有任何地方会报错。

两道防线：

1. **提示词**（`ID_CONVENTION_RULE` 的措辞同时写在 blueprint 与 opening pack
   的 system prompt 里）：从源头告诉模型前缀不可缩写；
2. **落库前归一化**（`canonicalize_pack` / `canonicalize_wave`）：模型不听话
   时把 `ch_xuwen` 收敛回 `char_xuwen`，并把整包内所有引用一起改。收敛是
   幂等的——`char_xuwen` 再过一遍还是 `char_xuwen`，所以重复生成不会让同一个
   角色在两个 ID 之间跳。
"""

from __future__ import annotations

from typing import Any

from app.schemas.bible_v3 import MODULE_ID_FIELD

#: 模块 → 约定前缀。改这里等于改全站约定，提示词里那份文字也要同步。
MODULE_ID_PREFIX: dict[str, str] = {
    "worlds": "world",
    "rules": "rule",
    "power_systems": "sys",
    "characters": "char",
    "relationships": "rel",
    "factions": "fac",
    "locations": "loc",
    "items": "item",
    "mysteries": "mys",
}

#: 模型爱用的缩写 → 收敛目标。只匹配「别名 + 下划线」，所以 `chapter_3`
#: 不会被 `ch` 误伤（它后面跟的是 `a` 而不是 `_`）。
_ID_ALIASES: dict[str, tuple[str, ...]] = {
    "worlds": ("world", "wd"),
    "rules": ("rule", "rl"),
    "power_systems": ("system", "sys", "ps"),
    "characters": ("character", "char", "ch", "person", "npc"),
    "relationships": ("relationship", "rel", "rs"),
    "factions": ("faction", "fac", "org"),
    "locations": ("location", "loc", "lo", "place", "site"),
    "items": ("item", "itm", "obj", "prop"),
    "mysteries": ("mystery", "mys", "my"),
}

#: 写进提示词的约定说明（blueprint 与 opening pack 共用同一段措辞）。
ID_CONVENTION_RULE = (
    "ID 前缀按模块固定、不可缩写：世界 world_、规则 rule_、能力体系 sys_、"
    "人物 char_、关系 rel_、势力 fac_、地点 loc_、道具 item_、谜题 mys_"
    "（如 char_protagonist、loc_shop、fac_nightshift）。"
    "人物一律 char_，不要写 ch_；地点不要写 lo_。"
)


def canonical_id(module: str, raw: str) -> str:
    """把一条业务 ID 收敛到约定前缀；认不出来的就补前缀，不猜含义。"""
    prefix = MODULE_ID_PREFIX.get(module)
    if not prefix:
        return raw
    value = (raw or "").strip()
    if not value:
        return value
    # 分隔符统一：`char-xuwen` / `char xuwen` 都当成 `char_xuwen`。
    value = value.replace("-", "_").replace(" ", "_")
    low = value.lower()
    if low == prefix or low.startswith(f"{prefix}_"):
        return low
    for alias in _ID_ALIASES.get(module, ()):
        if low.startswith(f"{alias}_") and len(low) > len(alias) + 1:
            return f"{prefix}_{low[len(alias) + 1:]}"
    return f"{prefix}_{low}"


def canonicalize_pack(payload: dict[str, Any]) -> list[str]:
    """归一化一整包（`{bible, genesis}` 或裸 bible），返回改动说明。

    Genesis 与 Bible 在同一个 payload 里，所以引用能在同一步一起改掉——
    分两次改就会留下「Bible 叫 char_x，Genesis 还叫 ch_x」的错位。
    """
    if not isinstance(payload, dict):
        return []
    bible = payload.get("bible") if isinstance(payload.get("bible"), dict) else payload
    return _canonicalize(bible, {module: module for module in MODULE_ID_FIELD}, root=payload)


def canonicalize_wave(spec: dict[str, str], payload: dict[str, Any]) -> list[str]:
    """归一化扩写波次里的 `new_*` 区块（新增实体同样不能让前缀漂）。

    `spec` 是「容器键 → 模块」（`WAVE_CREATION_BLOCKS[wave]`），由调用方传进来，
    免得这里反过来 import 管线模块。
    """
    if not spec or not isinstance(payload, dict):
        return []
    return _canonicalize(payload, dict(spec), root=payload)


def _canonicalize(
    container: dict[str, Any], spec: dict[str, str], *, root: dict[str, Any]
) -> list[str]:
    """按 `spec`（容器键 → 模块）改写 ID，再在整个 `root` 上同步引用。"""
    remap: dict[str, str] = {}
    for key, module in spec.items():
        rows = container.get(key)
        if not isinstance(rows, list):
            continue
        id_field = MODULE_ID_FIELD.get(module)
        if not id_field:
            continue
        taken = {
            str(row.get(id_field) or "")
            for row in rows
            if isinstance(row, dict)
        }
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw = row.get(id_field)
            if not isinstance(raw, str) or not raw.strip():
                continue
            fixed = canonical_id(module, raw)
            if fixed == raw:
                continue
            if fixed in taken:
                # 撞号：两条实体收敛到同一个 ID。保留原值，让下游按原样用，
                # 也不在这里悄悄合并——合并该由作者决定。
                continue
            row[id_field] = fixed
            taken.discard(raw)
            taken.add(fixed)
            remap[raw] = fixed
    if remap:
        _remap_references(root, remap)
    return [f"{old} → {new}" for old, new in remap.items()]


def _remap_references(node: Any, remap: dict[str, str]) -> None:
    """原地替换所有「值正好等于旧 ID」的字符串（含大小写不一致的写法）。"""
    lowered = {old.lower(): new for old, new in remap.items()}
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str):
                node[key] = remap.get(value) or lowered.get(value.lower()) or value
            else:
                _remap_references(value, remap)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if isinstance(value, str):
                node[index] = remap.get(value) or lowered.get(value.lower()) or value
            else:
                _remap_references(value, remap)


__all__ = [
    "ID_CONVENTION_RULE",
    "MODULE_ID_PREFIX",
    "canonical_id",
    "canonicalize_pack",
    "canonicalize_wave",
]
