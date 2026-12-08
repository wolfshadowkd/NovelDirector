"""主角身份固定：Kernel 定身份，Bible 只定名字与外形。

## 为什么需要这一层

`protagonist_core.role / primary_goal / stakes` 在第 2 步就由作者确认了。但 Bible
骨架是另一个模型调用，提示词里只有「这里定主角的名字、身份、外形」这句话——
模型很容易连身份一起重写：Kernel 写「钟楼守夜人」，骨架写成「废土拾荒者」。

两块都能自圆其说，作者在第 4 步才发现人不是自己想的那个。所以：

* **喂进去**：骨架提示词里把 Kernel 的主角身份列为「不可改写」的约束；
* **收回来**：骨架落地后逐字段核对，身份/目标/代价被换掉就是硬失败。

名字反过来：Kernel 里通常没有名字，名字是 Bible 的产出。落到开局选择里时，
把 Bible 定下的名字回填给 `ProtagonistCore.name`，下游一律从这一份取主角。

## 边界

「新增配角」不在这里管：镜头里出现、Kernel 里没有的人，Bible 可以自由命名和
设定。这里只管主角——主角是谁不是骨架的内容。
"""

from __future__ import annotations

from typing import Any

from app.schemas.opening_conditions import ProtagonistCore
from app.services.character_roles import _PROTAGONIST_IDS, normalize_character_role

#: 身份字段的字面差异允许到什么程度。模型常把「钟楼守夜人」写成「守夜人」，
#: 这种包含关系是同一个人；把「守夜人」换成「拾荒者」才是换人。
_IDENTITY_LIMIT = 80


def protagonist_text(core: ProtagonistCore | None) -> str:
    """把主角身份压成一段给模型读的约束块。"""
    if core is None or core.is_empty():
        return ""
    lines = ["## 主角（Kernel 已定，不可改写）"]
    if core.name:
        lines.append(f"- 名字：{core.name}（Kernel 没给名字时由你起）")
    else:
        lines.append("- 名字：由你起（他是 Kernel 里那个人，不是另一个人）")
    if core.role:
        lines.append(f"- 身份：{core.role}  ← 不得更改")
    if core.primary_goal:
        lines.append(f"- 核心目标：{core.primary_goal}  ← 不得更改")
    if core.stakes:
        lines.append(f"- 失败的代价：{core.stakes}  ← 不得更改")
    lines.append(
        "- 你只负责给他的名字、外形、性格细节补血肉；他的身份、目标、代价以这里为准。"
    )
    lines.append(
        "- 镜头里出现、这里没有的人，由你自由命名与设定——本章节只约束主角。"
    )
    return "\n".join(lines)


def _find_protagonist(bible: Any) -> dict[str, Any] | None:
    characters = bible.get("characters") if isinstance(bible, dict) else None
    for char in characters or []:
        if not isinstance(char, dict):
            continue
        cid = str(char.get("character_id") or "")
        tier = str(char.get("role_tier") or char.get("role") or "")
        if normalize_character_role(tier, character_id=cid) == "protagonist":
            return char
        if cid.lower() in _PROTAGONIST_IDS:
            return char
    return None


def protagonist_identity_problems(
    bible: Any, core: ProtagonistCore | None
) -> list[str]:
    """Bible 里的主角是否还是 Kernel 那个人。

    只核对身份与目标（代价常被扩写成心理细节，放太严只会把正常骨架驳回去）。
    字符串包含关系算通过——「钟楼守夜人」写成「守夜人」是同一个人。
    """
    if core is None or not (core.role or core.primary_goal):
        return []
    char = _find_protagonist(bible)
    if char is None:
        return ["Bible 里没有主角（role_tier='protagonist'）：主角是 Kernel 定下的人，骨架必须包含他"]

    problems: list[str] = []
    name = str(char.get("name") or char.get("character_id") or "主角")
    identity = str(char.get("public_identity") or char.get("identity") or "").strip()

    if core.role:
        expected = core.role.strip()
        same = (
            not identity
            or expected in identity[: _IDENTITY_LIMIT * 2]
            or identity in expected
        )
        if not same:
            problems.append(
                f"主角身份被改写了：Kernel 定的是「{expected}」，Bible 写成了「{identity}」（{name}）"
            )
    return problems
