"""静态关系在提示词里的呈现。

`relationship_states[].character_ids` 只有两个槽位，这两端本该是人物。但 Bible
允许「角色 ↔ 势力」（「许安隶属规则司」），这类关系进运行时后两端会带势力 ID。
原样喂给导演，他就会把 `fac_01` 填进 `relationship_updates.character_ids`，
渲染器再把它当专有名词抄进正文。

所以提示词里：人际关系原样保留；含势力的一方改成它的名字（放进 `party`），
`character_ids` 只留真正的人。
"""

from __future__ import annotations

from typing import Any


def _name_of(value: Any, names: dict[str, str]) -> str:
    """ID 换成名字；认不出的原样保留。"""
    text = str(value or "").strip()
    return names.get(text, text)


def faction_names(bible: Any) -> dict[str, str]:
    """势力 ID → 名字。含势力的关系要显示「规则司」而不是 `fac_01`。"""
    factions = getattr(bible, "factions", None)
    if factions is None and isinstance(bible, dict):
        factions = bible.get("factions") or []
    names: dict[str, str] = {}
    for item in factions or []:
        if isinstance(item, dict):
            fid, name = item.get("faction_id"), item.get("name")
        else:
            fid, name = getattr(item, "faction_id", None), getattr(item, "name", None)
        if fid and name:
            names[str(fid)] = str(name)
    return names


def character_names(bible: Any) -> dict[str, str]:
    """角色 ID → 名字。"""
    characters = getattr(bible, "characters", None)
    if characters is None and isinstance(bible, dict):
        characters = bible.get("characters") or []
    names: dict[str, str] = {}
    for item in characters or []:
        if isinstance(item, dict):
            cid, name = item.get("character_id"), item.get("name")
        else:
            cid, name = getattr(item, "character_id", None), getattr(item, "name", None)
        if cid and name:
            names[str(cid)] = str(name)
    return names


def resolve_relationship_parties(
    relationships: Any, bible: Any
) -> list[dict[str, Any]]:
    """把静态关系里的势力一方换成名字，避免它冒充「搭档角色」。

    `relationship_states[].character_ids` 只有两个槽位，这两端本该是人物。
    Bible 里允许「角色 ↔ 势力」（「许安隶属规则司」），这类关系进运行时后两端
    变成 `["char_xu_an", "fac_01"]`——导演看到的是内存主键，并会照着往
    `relationship_updates.character_ids` 里填，渲染器再把 `fac_01` 当专有名词
    抄进正文。

    所以喂给提示词时：人际关系原样保留；含势力的一方改成它的中文名
    （放进 `party`），`character_ids` 只留真正的人。
    """
    factions = faction_names(bible)
    characters = character_names(bible)
    out: list[dict[str, Any]] = []
    for rel in relationships or []:
        if not isinstance(rel, dict):
            out.append(rel)
            continue
        ids = [str(cid).strip() for cid in (rel.get("character_ids") or []) if str(cid).strip()]
        known = [cid for cid in ids if cid in characters]
        # 只有确实指到某个势力时才改口径；认不出的 ID 保持原样，让作者看见。
        unknown = [cid for cid in ids if cid not in characters and cid in factions]
        if not unknown:
            out.append(rel)
            continue
        label = str(rel.get("relation_type") or rel.get("relation_label") or "").strip()
        names = {**factions, **characters}
        party = " — ".join(_name_of(cid, names) for cid in ids)
        out.append(
            {
                **rel,
                "character_ids": known,
                "party": f"{party}（{label}）" if label else party,
            }
        )
    return out


__all__ = ["character_names", "faction_names", "resolve_relationship_parties"]
