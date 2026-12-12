"""沙盒引擎：推进步、线索发现、触发器求值、换舞台。

这里只放**确定性**逻辑。所有「发生了什么」都由状态决定，模型只负责渲染：

- 时钟走几格：由本拍实际行动命中 `ticks_on` 的次数决定，不用章号平均分摊；
- 线索发现：由本拍去过的地点与做的事命中 `discoverable_by` 决定；
- 触发器：只看沙盒与运行时状态里的 flag / counter / clue / clock 值；
- 换舞台：只由 `exit_condition` 的可判定条件决定。

换舞台时**没被发现的线索会被转化**，而不是报「伏笔未回收」：作者没去查，
秘密就以更危险的形式跟着主角走——这才是有意义的选择。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any

from app.schemas.sandbox import (
    Sandbox,
    SandboxClock,
    SandboxClue,
    SandboxTrigger,
    TriggerCondition,
)

logger = logging.getLogger("noveldirector.sandbox")


@dataclass
class TurnContext:
    """本拍做了什么。只使用可观测的东西：行动文字、地点、状态增量。"""

    action_text: str = ""
    scene_location: str = ""
    state: dict = field(default_factory=dict)

    def haystack(self) -> str:
        return f"{self.action_text} {self.scene_location}".strip()


def _flags(state: dict) -> dict:
    snapshot = state.get("world_snapshot") if isinstance(state, dict) else {}
    flags = (snapshot or {}).get("world_flags") if isinstance(snapshot, dict) else {}
    return flags if isinstance(flags, dict) else {}


def _counters(state: dict) -> dict:
    """计数器从 `world_flags` 里读：模型写入的状态增量就在这里落地。"""
    flags = _flags(state)
    counters = flags.get("counters")
    return counters if isinstance(counters, dict) else {}


def _matches(patterns: list[str], text: str) -> bool:
    """`ticks_on` / `discoverable_by` 用关键词或通配符。

    完全按字面相等匹配太脆：导演写「在通风管道里憋气」和规则写「通风管道」
    永远对不上，时钟就永远不走，作者看到的是一只假钟。
    """
    if not patterns:
        return False
    lowered = text.lower()
    for pattern in patterns:
        p = str(pattern).strip().lower()
        if not p:
            continue
        if "*" in p or "?" in p:
            if fnmatch(lowered, p):
                return True
            continue
        if p in lowered:
            return True
    return False


def tick_clocks(sandbox: Sandbox, ctx: TurnContext) -> list[str]:
    """按本拍实际行动推进时钟；返回到期/填满的事件描述。

    countdown：命中一次 `ticks_on` 就减 `tick_amount` 格；到 0 兑现 `on_expire`。
    progress：命中一次就加一格；填满触发 `on_expire`。

    没命中就不走：这是「犹豫也会走」和「不行动钟就不动」的分界。
    """
    events: list[str] = []
    text = ctx.haystack()
    for clock in sandbox.running_clocks():
        if not _matches(clock.ticks_on, text):
            continue
        amount = clock.tick_amount
        if clock.kind == "countdown":
            clock.step = max(0, clock.step - amount)
            if clock.step == 0:
                clock.spent = True
                if clock.on_expire:
                    events.append(f"{clock.name}到期：{clock.on_expire}")
        else:
            clock.step = min(clock.total_steps, clock.step + amount)
            if clock.step >= clock.total_steps:
                clock.spent = True
                if clock.on_expire:
                    events.append(f"{clock.name}满格：{clock.on_expire}")
    return events


#: 整章结算时，一次行动最多算几格。一章写满 4 拍，每拍犹豫一次 = 4 格。
#: 章级结算累计最多也给 4 格，后面的章节不会把同一个钟重复扣光。
_CHAPTER_TICK_CAP = 4


def _record_chapter_ticks(clock: SandboxClock, before: int) -> None:
    moved = abs(int(getattr(clock, "step", 0)) - int(before))
    if moved <= 0:
        return
    applied = _chapter_ticks(clock)
    # 沙盒时钟迟早要带「这一章章级结算已走几格」这类模块私有状态，干脆把它
    # 变成一个正式字段；旧沙盒行里没有这个键，默认 0。
    clock.chapter_ticks = min(
        _CHAPTER_TICK_CAP, max(_chapter_ticks(clock), applied + moved)
    )


def _chapter_ticks(clock: SandboxClock) -> int:
    return int(getattr(clock, "chapter_ticks", 0) or 0)


def tick_clocks_for_chapter(sandbox: Sandbox, ctx: TurnContext) -> list[str]:
    """章定稿结算：按整章文本命中次数推进，而不是按章号平均分摊。

    章级结算不能复用「命中一次走一格」：一整章正文里「犹豫」可能出现五六次，
    而回合级结算每一拍本来就只走一格。这里按命中次数走格，上限 4 格。

    回合级结算已经把走过的那几格写回沙盒了，这里只补「本章章级额度里还没走的部分」
    （每章累计上限 4 格）：否则同一章会被重复扣一遍，钟在作者看不到的时候被扣空。
    """
    events: list[str] = []
    for clock in sandbox.running_clocks():
        # 这一章在章级结算里已经走过几格（上一章结算时记下的）
        applied = _chapter_ticks(clock)
        remaining = max(0, _CHAPTER_TICK_CAP - applied)
        if remaining == 0 or not _matches(clock.ticks_on, ctx.haystack()):
            continue
        before = clock.step
        amount = min(clock.tick_amount * remaining, clock.total_steps)
        if clock.kind == "countdown":
            clock.step = max(0, clock.step - amount)
            if clock.step == 0:
                clock.spent = True
                if clock.on_expire:
                    events.append(f"{clock.name}到期：{clock.on_expire}")
        else:
            clock.step = min(clock.total_steps, clock.step + amount)
            if clock.step >= clock.total_steps:
                clock.spent = True
                if clock.on_expire:
                    events.append(f"{clock.name}满格：{clock.on_expire}")
        _record_chapter_ticks(clock, before)
    return events


def find_clues(sandbox: Sandbox, ctx: TurnContext) -> list[SandboxClue]:
    """本拍是否碰到了某条线索：只看线索的 `discoverable_by` 是否命中。"""
    found: list[SandboxClue] = []
    text = ctx.haystack()
    for clue in sandbox.open_clues():
        if _matches(clue.discoverable_by, text):
            clue.found = True
            found.append(clue)
    return found


def _condition_holds(cond: TriggerCondition, sandbox: Sandbox, ctx: TurnContext) -> bool:
    key = str(cond.key or "").strip()
    if cond.kind == "flag":
        actual = _flags(ctx.state).get(key)
    elif cond.kind == "counter":
        actual = _counters(ctx.state).get(key, 0)
    elif cond.kind == "clue":
        clue = sandbox.clue(key)
        return bool(clue and clue.found)
    elif cond.kind == "clock":
        clock = sandbox.clock(key)
        return bool(clock and clock.spent)
    else:  # pragma: no cover - Literal 已限制取值
        return False

    if cond.op == "has":
        return actual is not None and bool(actual)
    if cond.op == "eq":
        return actual == cond.value
    try:
        left, right = float(actual), float(cond.value)
    except (TypeError, ValueError):
        return False
    return left >= right if cond.op == "gte" else left <= right


def trigger_ready(trigger: SandboxTrigger, sandbox: Sandbox, ctx: TurnContext) -> bool:
    if trigger.fired and trigger.once:
        return False
    return bool(trigger.when) and all(
        _condition_holds(cond, sandbox, ctx) for cond in trigger.when
    )


def fire_triggers(sandbox: Sandbox, ctx: TurnContext, *, turn_no: int = 0) -> list[str]:
    """求值所有触发器；返回被触发的描述（调用方写进本拍事件摘要并回灌状态）。"""
    fired: list[str] = []
    for trigger in sandbox.triggers:
        if not trigger_ready(trigger, sandbox, ctx):
            continue
        trigger.fired = True
        trigger.fired_at_turn = turn_no
        fired.append(f"{trigger.name or trigger.trigger_id}：{trigger.then}")
    return fired


def evaluate_persisted_turn(sandbox: Sandbox, state: dict, action_text: str, scene_location: str) -> dict[str, Any]:
    """回合级结算：把这一拍写进沙盒，并返回要回灌到本章事件摘要的文字。

    和章定稿时的整章结算分开：章定稿用的是**整章正文**，会重复命中同一批线索；
    回合结算用的是**这一拍的行动**，时钟才会按「这一次犹豫」走一格。
    """

    ctx = TurnContext(action_text=action_text, scene_location=scene_location, state=state)
    found = [clue.model_dump(mode="json") for clue in find_clues(sandbox, ctx)]
    clocks = tick_clocks(sandbox, ctx)
    triggers = fire_triggers(sandbox, ctx, turn_no=0)
    return {"found_clues": found, "clock_events": clocks, "trigger_events": triggers}


def exit_condition_met(sandbox: Sandbox, ctx: TurnContext) -> bool:
    """出口条件是否满足。

    条件由沙盒作者写成一句话 + 一个可判定的 flag 名（`exit_condition` 的文本
    用来给读者看，判据用 `world_flags`）。没有可判定依据时**不自动离开**：
    换舞台是重事件，宁可由作者手动触发。
    """
    key = _exit_flag_key(sandbox)
    if not key:
        return False
    return bool(_flags(ctx.state).get(key))


def _exit_flag_key(sandbox: Sandbox) -> str:
    """出口判据的 flag 名：出口条件里写了 `flag:<name>` 就用它。"""
    text = sandbox.exit_condition or ""
    marker = "flag:"
    if marker in text:
        tail = text.split(marker, 1)[1].strip()
        # flag 名里只允许字母、数字与下划线：紧跟其后的中文说明不能并进键名。
        match = re.match(r"[A-Za-z0-9_]+", tail)
        return match.group(0) if match else ""
    return ""


def convert_missed_clues(sandbox: Sandbox) -> list[str]:
    """换舞台时把没被发现的线索转成新压力，而不是报「未回收」。"""
    converted: list[str] = []
    for clue in sandbox.open_clues():
        clue.converted_to = "unresolved_pressure"
        converted.append(f"{clue.surface} → 以更危险的形式延后暴露")
    return converted


__all__ = [
    "TurnContext",
    "convert_missed_clues",
    "evaluate_persisted_turn",
    "exit_condition_met",
    "find_clues",
    "fire_triggers",
    "tick_clocks",
    "tick_clocks_for_chapter",
    "trigger_ready",
]
