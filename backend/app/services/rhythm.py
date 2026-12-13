"""运行时节奏温控器：把契约里的「节奏纪律」变成可执行的计数。

为什么不在 `RuntimeStateV2` 里放计数器：那份结构是 `Genesis + Σ Delta` 的纯函数
结果，每个 Delta 都携带「上一回是哪种爽点」这类叙事上下文，state_version 对账就
会被污染，而且一旦 Delta 重放结果就会漂移。节奏是**观测量**，从已提交的事件序列
派生出来即可，重建时也一定一致。

三个计数器对应契约里三条最常见、也最容易沦为空话的节奏纪律：

1. `last_payoff_track` —— 上一次兑现的爽点走的是哪条轨（规则攻防 / 口碑日常 / 无）。
   连续两次走同一条轨，下一回合至少要给一个换轨的选项。
2. `consecutive_pressure_turns` —— 连续吃了多少次纯受压。连续两次后，下一回合给
   一个「荒诞解构翻盘」的出路，否则读者会当成连载又臭又长。
3. `events_since_sidechar_seed` —— 距离上一次「埋下一个被坑配角」过了几个事件。
   隔太久，未来就没有可以拉来的盟友，只能凭空造人。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

#: 判定「规则攻防」的线索词。宁可误判成规则轨，也不要漏判——漏判时节奏器
#: 不会提醒换轨，问题反而更大。
_RULE_COMBAT_HINTS = (
    "规则",
    "条文",
    "守则",
    "条款",
    "漏洞",
    "判定",
    "违规",
    "登记",
    "上报",
    "辩",
    "攻防",
)
#: 判定「口碑日常」的线索词。
_SOCIAL_HINTS = (
    "口碑",
    "名声",
    "称呼",
    "绰号",
    "改口",
    "叫他",
    "邻里",
    "街坊",
    "邻居",
    "熟人",
    "帮忙",
    "帮个忙",
    "人情",
    "面子",
    "日常",
)
#: 判定「纯受压」的线索词：一个方案里出现了代价，却没有出现任何主动反制。
_PRESSURE_HINTS = ("代价", "失去", "被扣", "被罚", "受伤", "丢", "欠")
#: 判定「翻盘 / 解构」的线索词。
_RELIEF_HINTS = ("翻盘", "拆穿", "反将", "荒诞", "解构", "反转", "将计就计")

_TURN_STATES = ("done", "accepted", "adopted")


@dataclass(frozen=True)
class RhythmState:
    """三只看上去很轻、但直接决定下一回合提示词的计数。"""

    #: 上一次兑现的爽点轨：rule_combat / status_social / none
    last_payoff_track: str = "none"
    #: 连续处于纯受压状态的回合数。
    consecutive_pressure_turns: int = 0
    #: 距离上一次埋下「被坑配角」过了多少个已提交事件。
    events_since_sidechar_seed: int = 0
    #: 已观察到的已提交事件数。0 = 还没东西可算。
    events_observed: int = 0

    @property
    def needs_track_switch(self) -> bool:
        """上一次已走规则攻防 → 这一回合必须给一条非战斗轨。"""
        return self.last_payoff_track == "rule_combat"

    @property
    def needs_relief_out(self) -> bool:
        """连续两回合纯受压 → 必须给一条荒诞解构的出路。"""
        return self.consecutive_pressure_turns >= 2

    @property
    def needs_sidechar_seed(self) -> bool:
        """两个以上事件没埋过「被坑配角」→ 提醒顺手埋一个。"""
        return self.events_since_sidechar_seed >= 2


def classify_track(text: str) -> str:
    """把一段回合文本归到一条爽点轨上。

    同时命中两类线索时判规则攻防：规则流作品的主轴是规则，口碑线通常只是
    它的副产品；反过来判会让节奏器频繁误以为「该换轨了」。
    """
    body = text or ""
    if any(word in body for word in _RULE_COMBAT_HINTS):
        return "rule_combat"
    if any(word in body for word in _SOCIAL_HINTS):
        return "status_social"
    return "none"


def option_text(option: Any) -> str:
    """取一个回合选项里用于分类的文本（标题 + 细纲 + 代价 + 分歧后果）。"""
    if not isinstance(option, dict):
        dump = getattr(option, "model_dump", None)
        option = dump() if callable(dump) else {}

    def _flat(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(str(item) for item in value)
        if isinstance(value, dict):
            return " ".join(str(item) for item in value.values())
        return ""

    parts = [
        _flat(option.get("title")),
        # 选前只剩一句意图与赌注；`turn_beat_outline` / `cost_paid` 是重排前的
        # 旧形状，留着兜底（旧快照与旧选项还在被读）。
        _flat(option.get("action_intent")),
        _flat(option.get("stakes_and_risk")),
        _flat(option.get("turn_beat_outline")),
        _flat(option.get("risk_or_cost")),
        _flat(option.get("cost_paid")),
    ]
    return " ".join(part for part in parts if part)


def is_pure_pressure(option: Any) -> bool:
    """这一回合是不是「只吃瘪、没有主动反制」。"""
    text = option_text(option)
    if not text:
        return False
    if any(word in text for word in _RELIEF_HINTS):
        return False
    # 「被登记」「被上报」这类被动语态出现时，也算受压
    return any(word in text for word in _PRESSURE_HINTS)


def derive_rhythm(
    events: Iterable[dict[str, Any]] | None,
    *,
    turns: Iterable[Any] | None = None,
) -> RhythmState:
    """从已提交事件 + 本回合的已采纳选项派生三个计数。

    `events` 是运行时里按时间顺序的已提交事件（`TimelineEventRecord` 的 dict 形态），
    每条要求带 `summary`；可选带 `track`（rule_combat / status_social）与
    `pure_pressure`（bool）。没有这两项时按文本推断。

    `turns` 是本回合实际落地的选项，只有「本回合还没提交事件」时才拿来补算
    last track——否则会和事件序列重复计数。
    """
    ordered = [e for e in (events or []) if isinstance(e, dict)]
    last_track = "none"
    pressure_run = 0
    since_seed = 0
    for event in ordered:
        track = str(event.get("track") or "").strip()
        if track not in {"rule_combat", "status_social", "none"}:
            track = classify_track(str(event.get("summary") or ""))
        if track != "none":
            last_track = track
        if event.get("pure_pressure"):
            pressure_run += 1
        else:
            pressure_run = 0
        if event.get("seeded_sidechar"):
            since_seed = 0
        else:
            since_seed += 1

    if not ordered:
        # 还没有提交事件：用本回合实际选中的选项补一个参考值。
        for turn in turns or []:
            track = classify_track(option_text(turn))
            if track != "none":
                last_track = track
                break

    return RhythmState(
        last_payoff_track=last_track,
        consecutive_pressure_turns=pressure_run,
        events_since_sidechar_seed=since_seed,
        events_observed=len(ordered),
    )


def rhythm_block(rhythm: RhythmState | None) -> str:
    """把手上有解释力的计数渲染成一段给导演台的提示。

    没有需要提醒的项时返回空串：每回合都贴一段「一切正常」只会稀释真正
    该被看见的提醒。
    """
    if rhythm is None or not rhythm.events_observed:
        return ""
    lines: list[str] = []
    if rhythm.needs_track_switch:
        lines.append(
            "- 上一回合的爽点走的是「规则攻防」。本回合请至少给一个方案走"
            "「口碑 / 身份」轨：用外人怎么看主角、怎么称呼他、谁欠他人情来兑现进展，"
            "而不是再一次拆规则条文。两条轨交替，读者才不会觉得每一场都在打同一架。"
        )
    if rhythm.needs_relief_out:
        lines.append(
            f"- 主角已经连续 {rhythm.consecutive_pressure_turns} 个回合只吃瘪。"
            "本回合三个方案里**必须有一个**能让局势出现荒诞或反将的解构式翻身"
            "（哪怕只翻回一小口气），否则读者会觉得这本书在虐待主角。"
        )
    if rhythm.needs_sidechar_seed:
        lines.append(
            f"- 已经 {rhythm.events_since_sidechar_seed} 个事件没有埋下「被坑配角」。"
            "如果本回合有规则事件，请顺手让一个在场配角成为这条规则坑得最惨的人——"
            "这是未来盟友的自然来源，不必另外介绍一个新角色。"
        )
    if not lines:
        return ""
    return "## 节奏温控（当前连载状态）\n" + "\n".join(lines) + "\n"


__all__ = [
    "RhythmState",
    "classify_track",
    "derive_rhythm",
    "is_pure_pressure",
    "option_text",
    "rhythm_block",
]
