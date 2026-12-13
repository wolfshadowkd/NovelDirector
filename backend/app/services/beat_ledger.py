"""节拍账本（v4.0 P1-7）：让 Narrator 知道"这一章已经演过什么"。

诊断里的第 4 号根因：**每回合失忆**。旧实现只把上一回合末尾 120 字塞进提示词，
还叮嘱"严禁重复最后一句话"——模型于是重复倒数第二句。日志里「空罐」演了两次、
最终稿里出现 8 次，就是这么来的。

120 字不够，因为它只说明"上一句怎么收的"，不说明"这一章已经发生过什么"。
所以需要一个结构化账本：

    T1｜林巡｜翻找冷柜｜结果：只找到空罐｜代价：无
    T2｜林巡｜砸开空罐｜结果：虫蛀，不能吃｜代价：暴露位置

它同时喂给两个地方：
    Narrator   「这些已经演过，严禁重演」
    Director    L2 的 `spent` 是同源信息（压力层的消耗账）

两者不重复：`spent` 记的是"打过的牌"，BeatLedger 记的是"演过的戏"。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.errors import BeatRepeated

__all__ = ["Beat", "BeatLedger", "BeatRepeated", "clip_result", "jaccard"]

#: 账本里"结果"的字数上限。它同时进提示词和界面：300 字的场景摘要塞进来，
#: Narrator 每回合都要多读 300 字，界面上一条拍会占掉五行。
_MAX_RESULT_CHARS = 120

_PUNCT = re.compile(r"[，。！？；、“”‘’：\s\n…—\-·]+")
#: 动作指纹里要抹掉的虚词：它们不承担"做了什么"的信息
_FILLER = ("的时候", "了一下", "自己的", "然后", "接着", "于是", "又开始", "继续")


def jaccard(a: str, b: str) -> float:
    """字符集 Jaccard。中文没有空格分词，字符集比词袋更稳。"""
    sa = {c for c in _PUNCT.sub("", a or "")}
    sb = {c for c in _PUNCT.sub("", b or "")}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def clip_result(text: str, limit: int = _MAX_RESULT_CHARS) -> str:
    """把"结果"压到一句话。按句号切，超了才截断——不要从半句中间砍。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    head = raw[: limit + 20]
    for sep in ("。", "；", "！", "？", "\n"):
        idx = head.rfind(sep)
        if idx >= limit // 2:
            return head[: idx + 1]
    return raw[:limit] + "…"


def _signature(action: str) -> str:
    """动作指纹：归一化后只留"做了什么"。

    只含动作、不含执行者——同一件事换个角色再做一遍，仍然是重演。
    """
    text = _PUNCT.sub("", action or "")
    for word in _FILLER:
        text = text.replace(word, "")
    return text


class Beat(BaseModel):
    """一回合演过的一件事。写清"谁 / 做了什么 / 结果 / 代价"。"""

    model_config = ConfigDict(extra="ignore")

    turn_no: int
    actor: str = ""
    action: str = ""
    result: str = ""
    cost: str = ""
    #: 动作指纹，由 `action` 确定性派生（见 `_signature`）。不接受外部赋值——
    #: 让调用方手填指纹，迟早会出现"指纹和动作不一致，判重静默失效"。
    signature: str = ""

    @model_validator(mode="after")
    def _derive_signature(self) -> Beat:
        object.__setattr__(self, "signature", _signature(self.action))
        return self

    @classmethod
    def from_option(
        cls,
        *,
        turn_no: int,
        option: Any,
        deltas: Any = None,
        resolution: Any = None,
    ) -> Beat:
        """从「选项 + 结算」抽一条 Beat。

        `action` 取作者选中的**意图**（`action_intent`）：账本要防的是"同一条路
        又走一遍"，而意图才是那条路的身份；结果与代价来自选后结算。

        旧记录里选项还带着 `turn_beat_outline` / `cost_paid` / `opposition`，
        一并读掉——断点恢复与回滚都会碰到重排前的历史。
        """
        outline = []
        if isinstance(option, dict):
            outline = option.get("turn_beat_outline") or []
        else:
            outline = getattr(option, "turn_beat_outline", None) or []

        action = str(outline[0]) if outline else ""
        fallback_result = str(outline[1]) if len(outline) > 1 else ""

        res = resolution if isinstance(resolution, dict) else (
            resolution.model_dump(mode="json") if hasattr(resolution, "model_dump") else {}
        )
        res_deltas = (res or {}).get("draft_deltas") or {}
        summary = str(res_deltas.get("timeline_event_summary") or "")
        cost = str((res_deltas.get("cost_paid") or {}).get("summary") or "")

        actor = ""
        if deltas is not None:
            if not summary:
                summary = getattr(deltas, "timeline_event_summary", "") or (
                    deltas.get("timeline_event_summary", "") if isinstance(deltas, dict) else ""
                )
            # 有角色状态变更时，取第一个"情绪/状态"变化当代价——它比 risk_or_cost 更接近真实代价
            updates = getattr(deltas, "character_updates", None) or (
                deltas.get("character_updates", []) if isinstance(deltas, dict) else []
            )
            for upd in updates or []:
                if isinstance(upd, dict):
                    actor = str(upd.get("character_id") or "")
                else:
                    actor = str(getattr(upd, "character_id", "") or "")
                if actor:
                    break
        if not actor:
            opp = getattr(option, "opposition", None) or (
                option.get("opposition") if isinstance(option, dict) else None
            )
            if opp is not None:
                actor = str(
                    getattr(opp, "actor", "") or (opp.get("actor", "") if isinstance(opp, dict) else "")
                )
        if not cost:
            paid = getattr(option, "cost_paid", None) or (
                option.get("cost_paid") if isinstance(option, dict) else None
            )
            if paid is not None:
                cost = str(
                    getattr(paid, "cost", "") or (paid.get("cost", "") if isinstance(paid, dict) else "")
                )
        if not cost:
            cost = str(
                getattr(option, "risk_or_cost", "") or (
                    option.get("risk_or_cost", "") if isinstance(option, dict) else ""
                )
            )

        return cls(
            turn_no=turn_no,
            actor=actor,
            action=action,
            result=clip_result(summary or fallback_result),
            cost=cost,
        )


class BeatLedger(BaseModel):
    """本章的节拍账本。只活在"这一章"里——跨章清空，否则提示词会越来越长。"""

    model_config = ConfigDict(extra="ignore")

    beats: list[Beat] = Field(default_factory=list)

    def add(self, beat: Beat) -> None:
        self.beats.append(beat)

    def as_prompt(self) -> str:
        if not self.beats:
            return "（本章尚未演过任何内容，这是第一拍）"
        return "\n".join(
            f"- T{b.turn_no}｜{b.actor or '（未标注）'}｜{b.action or '（未标注）'}"
            f"｜结果：{b.result or '（未记录）'}｜代价：{b.cost or '无'}"
            for b in self.beats
        )

    def as_action_list(self) -> list[str]:
        return [b.action for b in self.beats if b.action]

    def find_repeat(self, action: str, *, exact_only: bool = False) -> Beat | None:
        """找出与 `action` 重复的那一拍。

        `exact_only=True` 只判字面归一化后完全相同——用于硬拦截；
        默认走 Jaccard > 0.6 的模糊判重——用于软提示（避免误杀合理承接）。

        阈值 0.6 而不是 0.7：中文动作短句字符少，一个"打开"就吃掉 2 个字符，
        「打开冷柜翻找」对「翻找冷柜」只有 0.67——0.7 会漏掉这类改写。
        """
        sig = _signature(action)
        if sig:
            for beat in self.beats:
                if beat.signature and sig == beat.signature:
                    return beat
        if exact_only:
            return None
        for beat in self.beats:
            if beat.action and jaccard(action, beat.action) > 0.6:
                return beat
        return None

    def is_repeat(self, action: str) -> bool:
        return self.find_repeat(action) is not None

    @classmethod
    def from_turn_history(cls, history: Iterable[dict[str, Any]]) -> BeatLedger:
        """从 `ctx["turn_history"]` 重建（断点恢复、进程重启后都靠这条路径）。"""
        ledger = cls()
        for item in history or []:
            if not isinstance(item, dict):
                continue
            option = item.get("selected_option") or {}
            beat = Beat.from_option(
                turn_no=int(item.get("turn_no") or len(ledger.beats) + 1),
                option=option,
                deltas=item.get("state_deltas"),
                resolution=item.get("resolution"),
            )
            # 优先用专门的短字段；老记录没有 `beat_result`，只能拿 timeline_summary
            # 截一句——那是整段场景摘要，不截会把账本撑成正文。
            beat.result = clip_result(
                str(item.get("beat_result") or item.get("timeline_summary") or "")
            ) or beat.result
            ledger.add(beat)
        return ledger
