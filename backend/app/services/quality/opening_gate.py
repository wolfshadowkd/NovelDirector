"""开篇三章硬闸门（v4.0）。

日志证据：`arc_01` 曾被规划成 1-5 章「废墟同行·情谊建立」，第 1 章目标是
「建立林澈与顾言的情谊与互补性格」。全书唯一的卖点（时间回溯）要等第 11 章
才出现——读者早走了。

这个闸门做两件事：

1. **结构校验**：第 1 章是否覆盖了 W1~W4 四个槽位。槽位写在
   `ChapterWaypoint.contract_slots` 上，由蓝图自己声明，闸门只看覆盖度——
   而不是看模型在某个字段里自述"我已经做到了"。让写蓝图的人自己判卷，
   是原方案里最容易被绕过的一处。
2. **与时间线禁区对齐**：如果机制被未解锁的 timeline_guard 挡住（例如
   「M3 手表未发生前严禁写入其结果」），那 W2 就**不允许**规划，否则蓝图
   一定写不出来，或者写出来就违规。这时 W2 从必填降为禁止，而不是报错。

被挡住本身不是缺陷，是约束。真正的缺陷是"蓝图声称会演，但物理上做不到"。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Sequence

__all__ = ["check_opening_contract", "check_guard_compat", "required_slots"]

_PLACEHOLDER = re.compile(r"(待定|未知|未定|TBD|\.\.\.|如：|或许|或者)")
_VAGUE = ("气氛", "隐隐", "莫名", "说不清", "仿佛有什么", "有些不对")
#: 钩子里允许的倒计时写法。中文数字也要认——模型很爱写"还剩三分钟"。
_CLOCK = re.compile(r"\d+\s*(分钟|小时|秒|天|日)|[一二三四五六七八九十百]+\s*(分钟|小时|秒|天|日)|还剩|只剩|倒计时")
_OPENING_BAN = ("建立关系", "铺垫", "介绍", "日常", "情谊建立")


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return {}


def _chapters(bp: Any) -> list[dict[str, Any]]:
    """兼容两种入参：单个 ChapterBlueprint，或含 chapters 的 ArcBlueprint。"""
    data = _as_dict(bp)
    chapters = data.get("chapters")
    if isinstance(chapters, list) and chapters:
        return [_as_dict(c) for c in chapters]
    if data.get("chapter_no"):
        return [data]
    return []


def _slots(chapter: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for wp in chapter.get("waypoints") or []:
        wp_dict = _as_dict(wp)
        for slot in wp_dict.get("contract_slots") or []:
            if isinstance(slot, str) and slot:
                found.setdefault(slot.upper(), []).append(wp_dict)
    return found


def required_slots(*, mechanism_visible: bool) -> set[str]:
    """机制被时间线锁住时，W2 不是必填项——它根本不该被规划。"""
    base = {"W1", "W3", "W4"}
    return base | ({"W2"} if mechanism_visible else set())


def check_guard_compat(
    bp: Any,
    contract: Any,
    mechanism_keywords: Sequence[str] | None = None,
) -> list[str]:
    """机制是否被未解锁的时间线禁区挡住；挡住却仍规划了 W2，就是硬错误。"""
    keywords = [k for k in (mechanism_keywords or []) if k]
    if not keywords:
        return []
    c_dict = _as_dict(contract)
    guards = [
        _as_dict(g)
        for g in (c_dict.get("timeline_guards") or [])
        if not _as_dict(g).get("unlocked", False)
    ]
    hits = [
        g for g in guards
        if any(k in (g.get("event_description") or "") for k in keywords)
    ]
    if not hits:
        return []

    chapters = _chapters(bp)
    ch1 = next((c for c in chapters if int(c.get("chapter_no") or 0) == 1), None)
    if not ch1:
        return []
    if "W2" not in _slots(ch1):
        return []
    g = hits[0]
    return [
        f"第 1 章规划了 W2（机制显形），但机制被时间线禁区锁定："
        f"{g.get('guard_id')}「{g.get('event_description')}」。"
        f"请移除 W2，或改用楔子豁免（≤200 字、不改状态、用户显式确认）"
    ]


def check_opening_contract(
    bp: Any,
    *,
    mechanism_visible: bool = True,
    contract: Any = None,
    mechanism_keywords: Sequence[str] | None = None,
) -> list[str]:
    """返回错误清单；空列表表示可以进 Director。"""
    errs: list[str] = []
    chapters = _chapters(bp)
    ch1 = next((c for c in chapters if int(c.get("chapter_no") or 0) == 1), None)
    if not ch1:
        return ["缺少第 1 章蓝图"]

    slots = _slots(ch1)
    for slot in sorted(required_slots(mechanism_visible=mechanism_visible)):
        if slot not in slots:
            errs.append(f"第 1 章缺少槽位 {slot}（waypoint.contract_slots 未覆盖）")
            continue
        text = " ".join((w.get("objective") or "") for w in slots[slot])
        if _PLACEHOLDER.search(text):
            errs.append(f"{slot} 的 objective 含占位符/择一写法：{text[:40]!r}")
        if slot == "W1" and any(v in text for v in _VAGUE):
            errs.append(f"W1 是氛围不是威胁：{text[:40]!r}")

    if "W2" in slots and not mechanism_visible:
        errs.append("机制不可见，但蓝图仍规划了 W2（应删除或改走楔子豁免）")

    turns = int(ch1.get("estimated_turns") or 0)
    if turns < 3:
        errs.append(f"第 1 章回合数 {turns} < 3，无法承载 4 个槽位")

    goal = ch1.get("chapter_goal") or ""
    if any(w in goal for w in _OPENING_BAN) and "机制" not in goal:
        errs.append(f"第 1 章目标仍在做铺垫：{goal!r}")

    hook = (_as_dict(ch1.get("exit_hook")).get("hook_target") or "")
    if hook and not _CLOCK.search(hook):
        errs.append(f"第 1 章钩子缺少可见倒计时：{hook!r}")

    if contract is not None and mechanism_keywords:
        errs.extend(check_guard_compat(bp, contract, mechanism_keywords))
    return errs


def _iter_texts(node: Iterable[Any]) -> Iterable[str]:
    """留作后续扩展：遍历蓝图里的所有字符串，做统一占位符扫描。"""
    for item in node:
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            yield from _iter_texts(item.values())
        elif isinstance(item, list):
            yield from _iter_texts(item)
