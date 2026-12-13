"""开篇三章硬闸门（v4.0）。

日志证据：`arc_01` 曾被规划成 1-5 章「废墟同行·情谊建立」，第 1 章目标是
「建立林澈与顾言的情谊与互补性格」。全书唯一的卖点（时间回溯）要等第 11 章
才出现——读者早走了。

这个闸门做两件事：

1. **结构校验**：第 1 章是否覆盖了 W1~W4 四个槽位。槽位写在
   `CommercialGuardrails.contract_slots` 上，由蓝图自己声明，闸门只看覆盖度——
   而不是看模型在某个字段里自述"我已经做到了"。让写蓝图的人自己判卷，
   是原方案里最容易被绕过的一处。

   2026-12-13 起槽位不再挂在 `waypoints` 上：waypoints 已删除（它把章节写成
   带台词的微剧本），契约只剩"这一章要做到哪几件事"这一层声明。
2. **与时间线禁区对齐**：如果机制被未解锁的 timeline_guard 挡住（例如
   「M3 手表未发生前严禁写入其结果」），那 W2 就**不允许**规划，否则蓝图
   一定写不出来，或者写出来就违规。这时 W2 从必填降为禁止，而不是报错。

被挡住本身不是缺陷，是约束。真正的缺陷是"蓝图声称会演，但物理上做不到"。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Sequence

__all__ = ["check_opening_contract", "check_guard_compat", "has_urgency_signal", "required_slots"]

_PLACEHOLDER = re.compile(r"(待定|未知|未定|TBD|\.\.\.|如：|或许|或者)")
_VAGUE = ("气氛", "隐隐", "莫名", "说不清", "仿佛有什么", "有些不对")
#: 钩子里的「明确倒计时」。中文数字也要认——模型很爱写"还剩三分钟"。
_CLOCK = re.compile(
    r"\d+\s*(分钟|小时|秒|天|日|更|刻)"
    r"|[一二三四五六七八九十百两]+\s*(分钟|小时|秒|天|日|更|刻)"
    r"|还剩|只剩|倒计时|来不及|最后|截止|期限"
)
#: 不靠数字、靠感官的时限信号：报点 / 天色 / 光源将尽 / 环境恶化节奏。
#:
#: 为什么允许它（2026-12-12，日志 d61184d1）：闸门原来硬要"具体数字 + 时间单位"，
#: 模型于是编出「过秤房还有四十分钟关窗」。这个数字一进 exit_hook，下游三套章节
#: 策略的 hook_target 全部被它绑死，作者选的三个方向其实通向同一个画面。
#: 读者能感觉到"时间在关"就够，数字不是必需品——反而是有害的确定性。
_SENSORY_CLOCK = (
    "报点", "更鼓", "打更", "铜锣", "钟声", "哨声", "号声",
    "天色", "天光", "日头", "太阳", "影子", "暮色", "天黑", "天亮", "入夜",
    "灯芯", "灯油", "油灯", "烛", "火把", "将尽", "快灭", "熄灭",
    "余震", "碎石", "落石", "塌", "水位", "涨潮", "退潮",
    "见底", "耗尽", "关窗", "关门", "落锁", "宵禁", "收摊", "封路",
)
_OPENING_BAN = ("建立关系", "铺垫", "介绍", "日常", "情谊建立")


def has_urgency_signal(hook: str) -> bool:
    """钩子里有没有「时间在关」的信号（明确倒计时，或可感官的时限）。"""
    if not hook:
        return False
    return bool(_CLOCK.search(hook)) or any(w in hook for w in _SENSORY_CLOCK)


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
    """这一章声明了哪些开篇契约槽位。

    只能从 `commercial_guardrails.contract_slots` 读：旧版的 `waypoints[].contract_slots`
    已随 waypoints 一起删除，不再兼容——那份数据正是把章节写成剧本的来源。
    """
    found: dict[str, list[dict[str, Any]]] = {}
    guardrails = _as_dict(chapter.get("commercial_guardrails"))
    for slot in guardrails.get("contract_slots") or []:
        if isinstance(slot, str) and slot:
            found.setdefault(slot.upper(), []).append(guardrails)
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
            errs.append(f"第 1 章缺少槽位 {slot}（commercial_guardrails.contract_slots 未覆盖）")
            continue
        text = " ".join(
            [
                str(w.get("onboarding_rules") or "")
                + " "
                + str(w.get("hook_requirement") or "")
                for w in slots[slot]
            ]
        )
        if _PLACEHOLDER.search(text):
            errs.append(f"{slot} 的护栏文案含占位符/择一写法：{text[:40]!r}")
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

    # 钩子只看**性质标准**。旧快照没有护栏时回退到 `exit_hook.hook_target`，
    # 那正是当年写死章末画面的字段——只为让老章节仍能通过校验。
    guardrails = _as_dict(ch1.get("commercial_guardrails"))
    hook = str(guardrails.get("hook_requirement") or "")
    if not hook:
        hook = _as_dict(ch1.get("exit_hook")).get("hook_target") or ""
    if hook and not has_urgency_signal(hook):
        errs.append(
            f"第 1 章钩子缺少紧迫时限信号：{hook!r}"
            "（写明确倒计时，或写读者能感觉到的时限：报点 / 天色 / 灯将尽 / 碎石越掉越快）"
        )

    if contract is not None and mechanism_keywords:
        errs.extend(check_guard_compat(bp, contract, mechanism_keywords))

    # 局面卡不得写剧本：要素是"可以碰的东西"，不是第几步做什么。
    errs.extend(_script_like_affordances(ch1))
    return errs


#: 剧本味：回合序号、步骤序号、以及把"碰了它以后一定发生什么"写死的句子。
_SCRIPT_MARKERS = (
    "第 1 回合", "第 2 回合", "第 3 回合", "第 4 回合", "第 5 回合",
    "第一步", "第二步", "第三步", "Step 1", "Turn 1", "Turn 2",
)


def _script_like_affordances(chapter: dict[str, Any]) -> list[str]:
    """要素里出现回合/步骤序号，或写成"台词 + 结果"的微剧本时报警。

    这不是审美洁癖：这种写法一旦进局面卡，导演台为了对齐会把整句抄进选项——
    选项还没给作者点，这一章已经演完了。
    """
    errs: list[str] = []
    for aff in chapter.get("scene_affordances") or []:
        a = _as_dict(aff)
        blob = f"{a.get('label') or ''} {a.get('detail') or ''} {a.get('trigger') or ''}"
        hit = next((m for m in _SCRIPT_MARKERS if m.lower() in blob.lower()), "")
        if hit:
            errs.append(f"局面要素「{a.get('label') or a.get('affordance_id')}」写成了剧本（含「{hit}」），应只写可以碰的东西")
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
