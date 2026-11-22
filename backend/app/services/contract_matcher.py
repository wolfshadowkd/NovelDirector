"""一条秘密是否在正文里被说出口：可解释、可复现的确定性判定。

为什么不复用 `facts.covers`：它是为「计划事实是否还在正文里」设计的，允许
60% 的双字组相似度，对「秘密有没有被泄露」这个判断太松——同一幕里出现同一个
角色名就会命中。这里要求**某一段原文被逐字包含**（或键名逐字出现），一段一段
算，最长命中的那段就是证据，便于事后解释为什么拦。
"""

from __future__ import annotations

import re

#: 与 `facts` 同口径的标点/空白切分。用字符集合表构造，避免正则里
#: 引号与反斜杠互相转义写错一个字符就把整条判断变成永久「不命中」。
_PUNCT_CHARS = (
    "\u3000，。！？、；：“”‘’（）《》…—·"
    " \t\n\r"
    ",.!?;:\"'()[]<>/\\|~`@#$%^&*+=_-"
)
_SPLIT = re.compile("[" + re.escape(_PUNCT_CHARS) + "]+")


def phrases(text_value: str, *, min_len: int = 3) -> list[str]:
    """把一条秘密拆成「说出口就算数」的短语：按标点切开，过短的丢弃。"""
    return [part for part in _SPLIT.split(text_value or "") if len(part) >= min_len]


def _bigrams(value: str) -> set[str]:
    return {value[index : index + 2] for index in range(len(value) - 1)}


def _recall(part: str, haystack: str) -> float:
    """`part` 的字二元组有多大比例出现在 `haystack` 里（0~1）。"""
    mine = _bigrams(part)
    if not mine:
        return 0.0
    return len(mine & _bigrams(haystack)) / len(mine)


def mentions(segment: str, fact: str, fact_key: str, *, threshold: float = 0.85) -> bool:
    """拍子文本是否已经把这秘密说出口。

    命中任一条即为越界：
    - 机器键名（fact_key）逐字出现；
    - 事实原文里任一短语逐字出现；
    - 整段几乎就是某条短语的改写（**字面**重叠 ≥ threshold）。

    第三条早先写的是「短语长度 / 整段长度 ≥ threshold」——那是个纯长度比例，
    不含任何内容比较：一段 11 字、与秘密毫无关系的拍子摘要，只要长度和那条
    11 字的秘密相当，就会被判成泄露。而这规则是 hard 档，误判直接拦渲染。
    现在要求真正的二元组重叠，长度只作为「短句才谈得上整段复述」的入口条件。
    """
    haystack = (segment or "").strip()
    if not haystack:
        return False
    if fact_key and fact_key in haystack:
        return True
    for part in [*phrases(fact), (fact or "").strip()]:
        if not part:
            continue
        if part in haystack:
            return True
        if len(haystack) <= len(part) * 2 and _recall(part, haystack) >= threshold:
            return True
    return False
