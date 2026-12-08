"""主角身份固定：Kernel 定身份，Bible 只定名字与外形。

## 为什么需要这一层

`protagonist_core.role / primary_goal / stakes` 在第 2 步就由作者确认了。但 Bible
骨架是另一个模型调用，提示词里只有「这里定主角的名字、身份、外形」这句话——
模型很容易连身份一起重写：Kernel 写「钟楼守夜人」，骨架写成「废土拾荒者」。

两块都能自圆其说，作者在第 4 步才发现人不是自己想的那个。所以：

* **喂进去**：骨架提示词的约束槽里写明「主角是 Kernel 里那个人，身份与目标不得改写」。
  不把身份/目标再抄一遍——Kernel 全文就在同一份提示词的上方，抄一遍只是回声；
* **收回来**：骨架落地后核对主角仍然是同一个人（身份被换掉就是硬失败）。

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

#: 两份身份至少共用的二元组个数。3 个字已经能表达「夜班/跑腿/守夜」这类身份核心词；
#: 少于这个数，说明两个身份只是碰巧用了同一座城市或同一个「跑」字。
_MIN_SHARED_BIGRAMS = 3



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


def _bigrams(text: str) -> set[str]:
    """中文字符二元组：忽略标点，也忽略「的/了/着」这类虚词造成的错位。

    子串匹配会把「底层夜班跑腿」和「底层夜班跑腿行的编外跑腿」判成 0%
    （中间多了一个「的」），这种改写恰恰是同一个人。二元组只看相邻两个字
    是否连着出现，能容忍这类语序与助词漂移。
    """
    chars = [c for c in text if "\u4e00" <= c <= "\u9fff"]
    return {chars[i] + chars[i + 1] for i in range(len(chars) - 1)}


def protagonist_identity_problems(
    bible: Any, core: ProtagonistCore | None
) -> list[str]:
    """Bible 里的主角是否还是 Kernel 那个人。

    只核对身份（目标与代价常被扩写成心理动机，放太严只会把正常骨架驳回去）。
    判定用二元组覆盖率：Kernel 身份里的字词至少有固定几个还在 Bible 身份里，就算同个人。
    实测：
      「…底层夜班跑腿…」→「夜城第七层夜班跑腿」（共用「夜城/层夜/夜班/班跑/跑腿」）= 5 个，同一人；
      「…底层夜班跑腿…」→「钟楼守夜人」、「废土拾荒者」= 0 个，是换人。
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
        actual = identity or ""
        want = _bigrams(expected)
        if actual and want:
            shared = len(want & _bigrams(actual))
            if shared < _MIN_SHARED_BIGRAMS:
                problems.append(
                    f"主角身份被改写了：Kernel 定的是「{expected}」，Bible 写成了「{actual}」（{name}）"
                )
    return problems
