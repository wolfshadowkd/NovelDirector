"""审计建议值的两道启发式护栏（供「一键修复」流水线复用）。

审计给的是「哪条设定有问题」，不是「改成什么值」。真正的写入由
`warning_fix` 的「模型给编辑清单 → 引擎逐条校验」完成，这个模块只提供两个
纯函数，用来挡住模型最容易犯的两种错：

* **指令当值**：`"将 story_premise 中『博士』改为『心理咨询师』"` 被当作
  `protagonist_core.role` 的新值交回来。写进去字段里就躺着一句修改说明，
  下一轮审计立刻判成「该字段填的是指令」——作者看到的是「修了，反而多出一条
  硬冲突」。
* **换汤不换药**：字段被写成一段语义几乎相同的话（调换语序、换近义词），
  复审照样报同一条问题，作者以为根本没修。

两处判定都刻意保守：宁可放过一段可疑的设定文本，也不要把正常内容误杀。
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from typing import Any

#: 「建议…」「请将…」这类句首。刻意不用单字前缀（`请`、`将`、`应`）：
#: 角色口头禅「请多指教」、势力名「将军府」都会误伤。
_INSTRUCTION_LEAD = re.compile(
    r"^\s*(?:"
    r"建议(?:将|把|修改|调整|统一|删除|新增|补充|改为|把该|把原)"
    r"|请(?:将|把|修改|调整|统一|删除|新增|补充|改为|在|对)"
    r"|(?:需要|需|应|应当|应该)(?:将|把|修改|调整|统一|删除|新增|补充|改为|是|与)"
    r"|(?:可|可以)考虑"
    r"|推荐(?:将|把|使用|改为|采用)"
    r"|(?:本|该|此)字段"
    r"|此处(?:应|需|建议|改为)"
    r"|(?:改为|改成|修改为|调整为|统一为|替换为|改写为|更新为)"
    r")"
)

#: 「把 A 改为 B」这种没有句首动词、但明显是在下指令的句式。
_INSTRUCTION_REWRITE = re.compile(
    r"^\s*(?:把|将).{0,40}?(?:改为|改成|修改为|调整为|统一为|替换为|改写为)"
)

#: 只在短文本里检查：长段落里出现「同步修改」可能只是设定内容本身。
_INSTRUCTION_TAIL = re.compile(
    r"(?:同步修改|同步调整|保持一致|并同步|同时修改|一并修改|一并调整|字段应填|填入该字段)"
)

#: 超过这个长度就不再按「指令」判定了：一段正经的设定文本本来就可能很长。
_INSTRUCTION_MAX_LEN = 200


def looks_like_instruction(value: Any) -> str | None:
    """这段文本是不是一条「怎么改」的说明，而不是「改成什么」。

    返回命中的原因（给作者看的），不是指令则返回 None。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _INSTRUCTION_LEAD.match(text):
        return "内容是一句修改说明，不是字段的值"
    if _INSTRUCTION_REWRITE.match(text):
        return "内容是一句修改说明（「把 A 改为 B」），不是字段的值"
    if len(text) <= _INSTRUCTION_MAX_LEN and _INSTRUCTION_TAIL.search(text):
        return "内容里带着「同步修改 / 保持一致」这类操作说明，不是字段的值"
    return None


#: 低于这个长度不做「换汤不换药」判定：`tier_name` 这类字段本来就是一个词对换，
#: 改一个字就是正经修改。
_COSMETIC_MIN_LEN = 30

#: 相似度阈值。实测样本（同一段外貌描写）：
#: 逐字相同 1.000、调换句子顺序 0.894~1.000、近义词替换 0.936、真改写 0.301。
#: 0.90 能挡住前三种，离真改写还有很大余量。
_COSMETIC_RATIO = 0.90

#: 明显压缩（删掉整句）不算换汤不换药——「去重」本身就是一种合法修法。
_COSMETIC_MAX_SHRINK = 0.85


def cosmetic_edit_reason(old: Any, new: Any) -> str | None:
    """这次修改是不是「换汤不换药」——字节变了，内容没变。

    实测里模型被「与当前值相同」拒过一次之后，会把同一段话**调换一下句子顺序**
    再交上来：`old_value == new_value` 拦不住它，于是字段被写成了一段语义完全
    相同的话，复审照样报同一条硬冲突——作者看到的就是「修了，但基本没变」。

    两种形态都算：
    1. 没有引入任何新字符（只是重排 / 删几个字），且长度没有明显缩短；
    2. 与旧值相似度 ≥ 90%（近义词替换、改两个修饰语）。
    """
    if not isinstance(old, str) or not isinstance(new, str):
        return None
    before, after = old.strip(), new.strip()
    if len(before) < _COSMETIC_MIN_LEN or not after:
        return None
    if len(after) < len(before) * _COSMETIC_MAX_SHRINK:
        return None

    introduced = Counter(after) - Counter(before)
    if not introduced:
        return "只调换了语序或删减了个别字，没有引入任何新的设定内容"

    ratio = difflib.SequenceMatcher(None, before, after).ratio()
    if ratio >= _COSMETIC_RATIO:
        return (
            f"与当前值有 {ratio:.0%} 相同，只是换了说法（近义词/语序），"
            "没有引入任何新的设定内容"
        )
    return None


__all__ = ["cosmetic_edit_reason", "looks_like_instruction"]
