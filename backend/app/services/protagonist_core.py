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

import re
from typing import Any

from app.schemas.opening_conditions import ProtagonistCore
from app.services.character_roles import _PROTAGONIST_IDS, normalize_character_role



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

    只核对身份（目标与代价常被扩写成心理动机，放太严只会把正常骨架驳回去）。
    判定按「Kernel 身份的分句在 Bible 里保留了几成」，详见函数体。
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
        # 把 Kernel 的原话按标点切开，看 Bible 保留了多大比例（按字数，不按段数：
        # 短分句「刚被」「无背景」全对上也顶不上一句身份描述）。低于三分之一就是换人。
        # 标点（含引号）一律当分隔符：「刚被“招”进夜城」与「刚被招进夜城」是同一个人。
        # 至少 3 字的分句才算身份描述：「刚被」「无战力」太短，凑不出身份；
        # 只有「底层夜班跑腿」「第一晚就撞进怪谈副本」真正说明了他是谁。
        segments = [
            seg.strip()
            for seg in re.split(r"[^\w]+", expected)
            if len(seg.strip()) >= 3
        ]
        if not segments:
            segments = [expected]
        # 按子串匹配率：Kernel 原话里有多少比例出现在 Bible 身份中。
        #   * 缩写到「刚被招进夜城的底层夜班跑腿」≈ 45%，是同一个人（只是没展开）；
        #   * 改成「…编外跑腿，无背景、无战力、无编制」≈ 29%，也是同一个人（换了说法）；
        #   * 整段换成「钟楼守夜人」= 0%，是换人。
        # 三分之一这条线，是按「模型改写了措辞但保留了事实」和「换了个身份」之间的
        # 实际分布定的；它只拦最明显的那一类，宁可放过也别把正常骨架驳回去。
        joined = "".join(segments)
        kept = sum(len(seg) for seg in segments if seg in actual)
        if actual and kept * 10 < len(joined) * 3:
            problems.append(
                f"主角身份被改写了：Kernel 定的是「{expected}」，Bible 写成了「{actual}」（{name}）"
            )
    return problems
