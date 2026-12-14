"""章节策略层（P2 / P3）：把「本章怎么写」从「具体情节」里拆出来。

架构规划阶段只给叙事目标、策略与锚点，**不给情节**；到章节部分，先生成几组
与全书策略一致、又能继承前几章情节的章节策略（本章目标 / 核心冲突 / 可用锚点 /
场景数与功能位 / 钩子指向），作者选定之后才开始逐场按需设计 scenes 与 beats。

这样做解决三个具体问题：

1. **场景不必一次设计好。** 旧实现要求 `ChapterBlueprint` 一次给出 2~4 个路标和
   全部回合细纲，于是第 1 回合就得想清第 4 回合演什么；一旦作者在第 2 回合改主意，
   后面全部作废。策略只固定「每场承担什么功能」（`SceneSlot`），具体场景按需生成。
2. **跑偏之后还能收回来。** 锚点带 `window`（最早 / 最晚场景）和 `substitutes`。
   窗口过了没落地，锚点转为 `missed`，可以顺延、可以顶替、也可以转成本章钩子的
   压力源——而不是「作者一旦偏离，这个锚点永远到不了」。
3. **收敛由代码判定，不靠模型的「叙事重力」自觉。** `slack = 剩余场景数 - 1`
   直接决定三个选项必须满足什么：余量足就自由，余量只剩一场就至少一个方案推进
   锚点，最后一场则强制收束。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from app.schemas.arc_blueprint import WordWindow


#: 场景功能位的词表。刻意用「功能」而不是「情节」——`escalate` 说的是
#: 「把代价抬上来」，不是「反派在配电房堵住主角」。
SceneSlotKind = Literal["open", "probe", "escalate", "cost", "turn", "converge"]

AnchorStatus = Literal["open", "due", "missed", "fulfilled", "deferred"]

ConvergenceMode = Literal["free", "advance", "converge"]


SLOT_LABELS: dict[str, str] = {
    "open": "开场锚定：把读者放进一个已经出问题的现场",
    "probe": "试探与交涉：双方交换信息、互相摸底，暴露立场差",
    "escalate": "加压：对手或环境把代价抬上来，堵掉最省事的那条路",
    "cost": "付出代价：要继续就必须失去点什么（关系/物品/时间/信息）",
    "turn": "反转：已确立的信息被推翻，读者对前面的理解需要重算",
    "converge": "收束：把本章目标落定，把没落地的东西转成下一章的压力",
}


class SceneSlot(BaseModel):
    """一个场景的**功能位**。不含具体情节，只回答「这一场必须完成什么工作」。"""

    index: int = Field(ge=1, description="1-based 场景序号")
    kind: SceneSlotKind = "probe"
    function: str = Field(
        default="",
        description="一句话说明本场的功能（禁止写具体情节、具体人物动作）",
    )

    @model_validator(mode="after")
    def _fill_function(self) -> "SceneSlot":
        if not self.function.strip():
            object.__setattr__(self, "function", SLOT_LABELS.get(self.kind, ""))
        return self


class ChapterAnchor(BaseModel):
    """本章的一个叙事锚点 = 一个必须发生的事（通常来自路标）。

    `window` 是 `[earliest, deadline]`（1-based 场景序号）。没有窗口的锚点等于
    「希望它发生」，有窗口才是「它必须在这几场里发生，否则就是事故」。
    `substitutes` 给出可以顶替它的其它锚点：作者把剧情带偏之后，替代项是唯一
    还能让本章落到单元目标上的路。
    """

    anchor_id: str
    label: str = ""
    window: list[int] = Field(default_factory=lambda: [1, 1])
    substitutes: list[str] = Field(default_factory=list)
    must_hit: bool = True

    @model_validator(mode="after")
    def _check_window(self) -> "ChapterAnchor":
        if len(self.window) != 2:
            raise ValueError(f"锚点 {self.anchor_id} 的 window 必须是 [earliest, deadline]")
        earliest, deadline = int(self.window[0]), int(self.window[1])
        if earliest < 1:
            earliest = 1
        if deadline < earliest:
            deadline = earliest
        object.__setattr__(self, "window", [earliest, deadline])
        return self

    @property
    def earliest(self) -> int:
        return self.window[0]

    @property
    def deadline(self) -> int:
        return self.window[1]


class ChapterStrategy(BaseModel):
    """一组章节策略。三组之间比的是「本章怎么论证」，不是「本章演什么」。"""

    strategy_id: str = Field(description="S1 | S2 | S3")
    title: str = Field(default="", max_length=60)
    chapter_goal: str = Field(description="本章结束时必须成立的事实")
    central_conflict: str = Field(description="谁要什么、谁在拦、拦的方式")
    anchor_ids: list[str] = Field(
        default_factory=list,
        description="本策略要用到的锚点 id，必须取自锚点池",
    )
    scene_budget: int = Field(default=3, ge=2, le=6, description="本章场景数（软预算）")
    scene_slots: list[SceneSlot] = Field(default_factory=list)
    hook_target: str = Field(default="", description="章末钩子要指向什么")
    #: v4.0：本章字数验收窗口。为空时收尾判定退回「只剩回合预算」。
    word_window: WordWindow | None = None
    tone: str = Field(default="", description="本章基调")
    risk: str = Field(default="", description="选它的代价 / 风险")
    divergence: str = Field(default="", description="选它，本章读起来会是什么样（必须与其它策略不同）")
    source: Literal["derived", "llm", "user"] = "llm"

    @model_validator(mode="after")
    def _check_slots(self) -> "ChapterStrategy":
        slots = list(self.scene_slots)
        if not slots:
            slots = default_slot_plan(self.scene_budget)
            object.__setattr__(self, "scene_slots", slots)
        if len(slots) != self.scene_budget:
            raise ValueError(
                f"策略 {self.strategy_id} 的场景功能位有 {len(slots)} 个，"
                f"但 scene_budget 是 {self.scene_budget}；两者必须一致"
            )
        # 序号补齐：模型经常把 index 写成 0 或全 1。
        for i, slot in enumerate(slots, start=1):
            if slot.index != i:
                object.__setattr__(slot, "index", i)
        if slots[0].kind != "open":
            raise ValueError(f"策略 {self.strategy_id} 的第一场必须是 open（开场锚定）")
        if slots[-1].kind != "converge":
            raise ValueError(f"策略 {self.strategy_id} 的最后一场必须是 converge（收束）")
        for slot in slots[:-1]:
            if slot.kind == "converge":
                raise ValueError(
                    f"策略 {self.strategy_id} 在第 {slot.index} 场就收束了，"
                    "收束只能出现在最后一场"
                )
        return self

    @property
    def slot_kinds(self) -> list[str]:
        return [s.kind for s in self.scene_slots]

    def slot_at(self, scene_index: int) -> Optional[SceneSlot]:
        for slot in self.scene_slots:
            if slot.index == scene_index:
                return slot
        return None


class ChapterStrategyOptions(BaseModel):
    """策略生成输出契约。"""

    strategies: list[ChapterStrategy] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _distinct(self) -> "ChapterStrategyOptions":
        if len(self.strategies) < 2:
            return self
        seen: set[tuple[str, str]] = set()
        for s in self.strategies:
            key = (_norm(s.chapter_goal), _norm(s.central_conflict))
            if key in seen:
                raise ValueError(
                    f"策略 {s.strategy_id} 与其它策略的「本章目标 + 核心冲突」完全一致，"
                    "这不算三组策略，只是同一组换了措辞"
                )
            seen.add(key)
        return self

    def __iter__(self):
        return iter(self.strategies)

    def __len__(self) -> int:
        return len(self.strategies)

    def __getitem__(self, idx: int) -> ChapterStrategy:
        return self.strategies[idx]


class AnchorState(BaseModel):
    """锚点在「已演 N 场」这一刻的状态。"""

    anchor_id: str
    label: str = ""
    window: list[int] = Field(default_factory=lambda: [1, 1])
    status: AnchorStatus = "open"
    substitutes: list[str] = Field(default_factory=list)

    @property
    def is_remaining(self) -> bool:
        return self.status in ("open", "due", "missed")


class ConvergenceState(BaseModel):
    """收敛余量与它强制的要求。

    `slack = scene_budget - used_scenes - 1`，即「当前这一场之后还剩几场」。
    slack 为 0 时当前场就是最后一场，必须收束。
    """

    scene_budget: int
    used_scenes: int
    slack: int
    mode: ConvergenceMode
    next_scene: int
    slot_kind: str = ""
    slot_function: str = ""
    #: v4.0：余量本身不再允许把本章提前收掉——本章什么时候结束由
    #: `ChapterExitState` 判定（字数窗口 + 钩子就绪 + 回合硬上限）。
    #: `converge` 只表示"这一场必须往收束上去"，不等于"这一场结束本章"。
    overrun: bool = False
    open_anchor_ids: list[str] = Field(default_factory=list)
    due_anchor_ids: list[str] = Field(default_factory=list)
    missed_anchor_ids: list[str] = Field(default_factory=list)
    remaining_anchor_ids: list[str] = Field(default_factory=list)
    note: str = ""

    @property
    def requirement(self) -> str:
        """给模型看的一句话硬约束。"""
        if self.overrun:
            return (
                "回合预算已经用尽：这一场**必须**落地一个剩余锚点，并以本章钩子收尾；"
                "不要再开新的支线。"
            )
        if self.mode == "free":
            return "余量充足：三个方案可以自由探索，但不要越位演后面场次的功能。"
        if self.mode == "advance":
            return (
                "余量只剩 1 场：三个方案里**至少有一个**必须在本场推进一个剩余锚点，"
                "否则本章收不住。"
            )
        return (
            "本场是预算内最后一场：**三个方案都必须**落地至少一个剩余锚点，"
            "并且以本章钩子收尾。字数没到窗口下限时，收在悬念帧上，不必把一切讲完。"
        )


def _norm(text: str) -> str:
    return "".join((text or "").split()).lower()


def default_slot_plan(scene_budget: int) -> list[SceneSlot]:
    """按场景数给出默认功能位骨架。

    只固定功能，不固定情节——所以同一份骨架用在悬疑章和动作章上都成立，
    差别由策略里的目标与冲突决定。
    """
    budget = max(2, int(scene_budget))
    middle: list[str]
    if budget <= 2:
        middle = []
    elif budget == 3:
        middle = ["escalate"]
    elif budget == 4:
        middle = ["probe", "escalate"]
    elif budget == 5:
        middle = ["probe", "escalate", "cost"]
    else:
        middle = ["probe", "escalate", "turn", "cost"][: budget - 2]
    kinds = ["open", *middle, "converge"]
    return [
        SceneSlot(index=i, kind=kind, function=SLOT_LABELS[kind])
        for i, kind in enumerate(kinds, start=1)
    ]


def derive_anchor_window(index: int, total: int, scene_budget: int) -> list[int]:
    """第 `index` 个（1-based）锚点在 `scene_budget` 场里的窗口。

    截止场按比例摊开，最后一个锚点的截止场永远是最后一场——这样「锚点全落地」
    与「本章收尾」是同一件事。

    每个锚点额外留一场宽限（`index + 1`）：开场戏经常只是把读者放进现场，
    第一场就要求落地第一个锚点会逼着导演台把整章的活压进第一场，后面几场
    反而无事可做。宽限只加一场，再多就等于没有窗口。

    最早场允许提前一场，让相邻两个锚点能在同一场合并，但不允许把全部锚点
    挤进第 1 场。
    """
    total = max(1, int(total))
    budget = max(1, int(scene_budget))
    deadline = max(index + 1, math.ceil(index * budget / total))
    deadline = min(deadline, budget)
    earliest = max(1, index - 1)
    return [earliest, deadline]


def anchor_states(
    anchors: list[ChapterAnchor],
    *,
    used_scenes: int,
    fulfilled_ids: set[str] | None = None,
) -> list[AnchorState]:
    """算出每个锚点此刻的状态。

    `used_scenes` 是**已经演完**的场景数，所以下一场的序号是 `used_scenes + 1`。
    """
    done = {str(x) for x in (fulfilled_ids or set())}
    next_scene = int(used_scenes) + 1
    out: list[AnchorState] = []
    for anchor in anchors:
        if anchor.anchor_id in done:
            status: AnchorStatus = "fulfilled"
        elif next_scene > anchor.deadline:
            status = "missed"
        elif next_scene >= anchor.earliest:
            status = "due"
        else:
            status = "open"
        out.append(
            AnchorState(
                anchor_id=anchor.anchor_id,
                label=anchor.label,
                window=list(anchor.window),
                status=status,
                substitutes=list(anchor.substitutes),
            )
        )
    return out


def convergence_state(
    strategy: ChapterStrategy,
    anchors: list[ChapterAnchor],
    *,
    used_scenes: int,
    fulfilled_ids: set[str] | None = None,
) -> ConvergenceState:
    """收敛余量 + 本场的硬要求。"""
    states = anchor_states(anchors, used_scenes=used_scenes, fulfilled_ids=fulfilled_ids)
    slack = int(strategy.scene_budget) - int(used_scenes) - 1
    if slack < 0:
        # 预算已用尽但本章还没收（字数没到窗口 / 钩子没就绪）：这一场必须收束。
        mode: ConvergenceMode = "converge"
    elif slack == 0:
        mode = "converge"
    elif slack == 1:
        mode = "advance"
    else:
        mode = "free"

    next_scene = int(used_scenes) + 1
    slot = strategy.slot_at(next_scene)
    return ConvergenceState(
        scene_budget=int(strategy.scene_budget),
        used_scenes=int(used_scenes),
        slack=slack,
        mode=mode,
        next_scene=next_scene,
        slot_kind=slot.kind if slot else "",
        slot_function=slot.function if slot else "",
        overrun=slack < 0,
        open_anchor_ids=[s.anchor_id for s in states if s.status == "open"],
        due_anchor_ids=[s.anchor_id for s in states if s.status == "due"],
        missed_anchor_ids=[s.anchor_id for s in states if s.status == "missed"],
        remaining_anchor_ids=[s.anchor_id for s in states if s.is_remaining],
        note=(
            f"第 {next_scene}/{strategy.scene_budget} 场，余量 {max(0, slack)} 场"
            + ("（已超软预算，必须收）" if slack < 0 else "")
        ),
    )


def anchor_closure(
    anchors: list[ChapterAnchor],
    states: list[AnchorState],
) -> dict[str, Any]:
    """章末结算：哪些锚点没落地，它们怎么处理。

    不假装它们发生了。没落地的锚点只有两条路：
    - 有替代锚点且替代锚点已落地 → 记为 `substituted`（功能已被满足）；
    - 否则 → 记为 `carried_to_hook`，转成下一章的压力源，写进章末钩子。
    """
    by_id = {a.anchor_id: a for a in anchors}
    fulfilled = {s.anchor_id for s in states if s.status == "fulfilled"}
    missed: list[dict[str, str]] = []
    carried: list[dict[str, str]] = []
    substituted: list[dict[str, str]] = []

    for state in states:
        if state.status == "fulfilled":
            continue
        anchor = by_id.get(state.anchor_id)
        subs = list(state.substitutes or (anchor.substitutes if anchor else []))
        hit_sub = next((s for s in subs if s in fulfilled), None)
        if hit_sub:
            substituted.append(
                {"anchor_id": state.anchor_id, "substitute_id": hit_sub, "label": state.label}
            )
        elif anchor is not None and anchor.must_hit:
            carried.append(
                {
                    "anchor_id": state.anchor_id,
                    "label": state.label,
                    "reason": "窗口已过且没有替代锚点落地",
                }
            )
        else:
            missed.append({"anchor_id": state.anchor_id, "label": state.label})

    return {
        "substituted": substituted,
        "carried_to_hook": carried,
        "dropped": missed,
        "all_must_hit_landed": not carried,
    }


# ---------------------------------------------------------------------------
# v4.0 收尾判定：字数窗口 + 钩子就绪 + 回合硬上限
# ---------------------------------------------------------------------------

#: 「钩子就绪」的时长/紧迫词表。只用于**判定读者的时间压力已建立**，不用于成文。
_CLOCK_WORDS: tuple[str, ...] = (
    "倒计时",
    "只剩",
    "还剩",
    "还有",
    "分钟",
    "小时",
    "秒",
    "天亮",
    "入夜",
    "日出",
    "午夜",
    "今夜",
    "今晚",
)

_HOOK_MIN_CHARS = 12


class ChapterExitState(BaseModel):
    """这一章现在能不能收尾。

    旧实现只有一条判据：`current_turn >= estimated_turns` → 本章结束。它同时造成两种事故：

    * **早泄**：700 字达成局面照样切章，发出去是一章残章；
    * **拖死**：3500 字还没达成也照样切章，后半章被压扁。

    v4.0 把「结束」拆成三个可判定的量，全部从已提交事件派生，不新增任何持久化计数器：

    * `word_window`：字数进入窗口下限，才允许收；
    * `hook_ready`：有一个**结构上成立**的钩子（见 `hook_ready` 的判据），才允许收；
    * `overrun`：回合软预算用尽。它**不再允许直接切章**，只把下一场切成加压收束。
    """

    can_close: bool
    reason: str = ""
    word_window: WordWindow
    #: 已经**成稿**的字数。互动片段不计入——它只是参考稿，不是正文。
    current_chars: int
    #: 本章已产出的 beat 数（结构层，来自结算）。收尾判据用它，不用片段字数。
    beats_total: int = 0
    #: 要收尾至少需要多少 beat，由字数窗口目标按 `CHARS_PER_BEAT` 折算。
    beats_needed: int = 0
    hook_ready: bool = False
    hook_reasons: list[str] = Field(default_factory=list)
    overrun: bool = False
    short: bool = False
    used_scenes: int = 0
    scene_budget: int = 0

    @property
    def badge(self) -> str:
        if self.can_close:
            return "可以把这一章收在这里"
        return self.reason


def clock_guard_ids(contract: Any) -> set[str]:
    """Timeline guard 里"带可见倒计时"的那些 id。

    `check_opening_contract` 用同一套词表要求第 1 章钩子必须写倒计时；这里把它反过来用：
    一个 guard 的阻塞规则里写了时长，说明它本身就是"正在倒计时的威胁"——
    它在第 1 场解锁，就等于作者已经承诺了倒计时，不需要再写一句。
    """
    guards = getattr(contract, "timeline_guards", None)
    if guards is None and isinstance(contract, dict):
        guards = contract.get("timeline_guards") or []
    out: set[str] = set()
    for guard in guards or []:
        if isinstance(guard, dict):
            gid = str(guard.get("guard_id") or guard.get("id") or "")
            text = " ".join(
                str(guard.get(k) or "") for k in ("blocking_rule", "event_description", "description")
            )
        else:
            gid = str(getattr(guard, "guard_id", "") or "")
            text = " ".join(
                str(getattr(guard, k, "") or "")
                for k in ("blocking_rule", "event_description", "description")
            )
        if gid and any(word in text for word in _CLOCK_WORDS):
            out.add(gid)
    return out


def hook_ready(
    turn_records: Sequence[Any],
    anchors: Sequence[ChapterAnchor],
    *,
    states: Sequence[AnchorState],
    same_scene: Sequence[str] | None = None,
    clock_guards: set[str] | None = None,
) -> tuple[bool, list[str]]:
    """「章末有一个真钩子」的结构判据——**不采信模型自己说"这里有悬念"**。

    模型每回合都能写一句"表针突然倒转"。要能被当作断章，它必须满足下面任一条：

    * `unlanded`：本章还有**必须落地**的锚点没完成——未完成本身就是下一章的引力；
    * `unspent`：本章桌上还有**没碰过**的局面要素——作者还没走到的那一步本身就是引力
      （旧版这里读 waypoints；要素没有"必须完成"这回事，所以判据是"还有没碰的"，不是"没做完"）；
    * `unpaid`：最近一场引入了一笔代价（丢东西 / 受伤 / 欠人情）而没有当场偿清——
      读者会追问它什么时候反噬；
    * `exposed`：最近一场泄露了一个非公开事实（"知道"类增量的 key 里有
      `secret` / `truth` / `hidden` / `真相`）——秘密外流是天然的悬念；
    * `clock`：最近一场解锁了一个自带倒计时的时间线禁区。

    检查的是**最近一场**而不是整章：第 1 场注册的秘密与代价早就被前面几场消化掉了，
    在结局帧上再提一次不算钩子。
    """
    covered = set(same_scene or ())
    last = turn_records[-1] if turn_records else None
    deltas = getattr(last, "state_deltas", None) if last is not None else None
    if deltas is None and isinstance(last, dict):
        deltas = last.get("state_deltas") or {}

    def _field(name: str) -> Any:
        if deltas is None:
            return []
        value = getattr(deltas, name, None)
        if value is None and isinstance(deltas, dict):
            value = deltas.get(name)
        return value or []

    must_hit = {a.anchor_id for a in anchors if a.must_hit}
    unlanded = [a.anchor_id for a in anchors if a.anchor_id in must_hit and a.anchor_id not in covered]
    # 桌上的要素还一项都没碰过：这一章显然还没走到"能断"的地方。
    # 旧版靠 waypoints 的"必须发生"提供这个引力；要素本身是机会、不是待办，
    # 所以判据取"整章一个都没碰"，碰过任意一个就不再拿它当钩子依据——
    # 否则每一章都会因为"桌上还有东西没碰"而永远收不了尾。
    unspent = False

    ops = _field("inventory_ops")
    costs = [
        str(getattr(op, "item_name", "") or (op.get("item_name") if isinstance(op, dict) else "") or "")
        for op in ops
        if str(getattr(op, "action", "") or (op.get("action") if isinstance(op, dict) else "") or "")
        in ("lose", "destroy", "transfer")
    ]
    uses = [
        str(getattr(op, "item_name", "") or (op.get("item_name") if isinstance(op, dict) else "") or "")
        for op in ops
        if str(getattr(op, "action", "") or (op.get("action") if isinstance(op, dict) else "") or "")
        == "use"
    ]
    unpaid = [
        name for name in costs
        if name and not any(name in used or used in name for used in uses if used)
    ]

    leaks = []
    for gain in _field("knowledge_gains"):
        key = str(
            getattr(gain, "fact_key", "")
            or (gain.get("fact_key") if isinstance(gain, dict) else "")
            or ""
        ).lower()
        if any(word in key for word in ("secret", "truth", "hidden", "真相", "秘密")):
            leaks.append(key)

    unlocked = {str(g) for g in _field("unlocks_guard_ids")}
    clocks = sorted(unlocked & {str(g) for g in (clock_guards or set())})

    reasons: list[str] = []
    if unlanded:
        reasons.append(f"还有必须落地的锚点没完成：{'、'.join(unlanded)}")
    if unspent:
        reasons.append("本章的局面要素一个都还没碰：还停在原地，断在这里不是钩子")
    if unpaid:
        reasons.append(f"代价未偿：{'、'.join(unpaid)}")
    if leaks:
        reasons.append(f"秘密外泄：{'、'.join(leaks)}")
    if clocks:
        reasons.append(f"解锁了倒计时威胁：{'、'.join(clocks)}")
    return bool(reasons), reasons


#: 一个 beat 在成稿里大致占多少字。
#:
#: 第 1 章成稿是 15 拍 / 2163 字 = 133 字/拍：一拍只够一句动作加一句解释，于是被迫
#: 注水，相邻两拍互相复述。300 字/拍才够一次完整交锋或一次情绪转折。收尾判据把它
#: 折算成"这一章至少需要几拍"，而不是去量互动片段的字数。
CHARS_PER_BEAT = 300


def beats_needed_for(word_window: WordWindow) -> int:
    """按目标字数折算这一章至少需要多少拍。

    用 `target` 而不是 `min`：`min` 是"允许收章的下限"，不是"写好一章的素材量"。
    1800 字下限折算出来只有 6 拍，2 个回合就收，后半章没东西可写。
    """
    target = int(getattr(word_window, "target", 0) or 0)
    if target <= 0:
        target = int(getattr(word_window, "min", 0) or 0)
    if target <= 0:
        return 0
    return max(1, -(-target // CHARS_PER_BEAT))


def evaluate_exit(
    *,
    current_chars: int,
    used_scenes: int,
    scene_budget: int,
    word_window: WordWindow,
    hook: tuple[bool, Sequence[str]] = (False, ()),
    beats_total: int = 0,
    beats_needed: int = 0,
) -> ChapterExitState:
    """本章能不能收在这里。

    两个判据，缺一不可：

    * **素材够不够**：已经产出的 beat 数够不够写成一章（按 `CHARS_PER_BEAT`
      折算）。互动片段的字数**不算**——它是参考稿，不是正文；拿它判收章会得到
      「片段够长、成稿才 1200 字」的残章。
    * **钩子成不成立**：见 `hook_ready`。

    做不到时给的是**下一场怎么演**的指令，不是"请再写一章"：`overrun` 让下一场
    进入加压收束，而不是把作者卡在原地。

    `beats_needed=0` 时退回旧的按字数判据，兼容只传字数的调用方。
    """
    ready, reasons = (bool(hook[0]), [str(r) for r in (hook[1] or ())])
    overrun = int(used_scenes) > int(scene_budget)
    at_last_scene = int(used_scenes) == int(scene_budget)

    if beats_needed > 0:
        enough_material = int(beats_total) >= int(beats_needed)
        gap_reason = (
            f"拍数还差 {int(beats_needed) - int(beats_total)} 拍（已写 {int(beats_total)} 拍，"
            f"目标 {int(beats_needed)} 拍 ≈ {word_window.target} 字）：继续演，不要在这里收章"
        )
    else:
        enough_material = current_chars >= word_window.min
        gap_reason = (
            f"字数还差 {word_window.min - current_chars} 字（当前 {current_chars}，"
            f"窗口 {word_window.min}~{word_window.max}）：继续演，不要在这里收章"
        )

    can_close = False
    reason = ""
    if not enough_material:
        reason = gap_reason
    elif not ready:
        reason = "这一场收得太干净了：本章还缺一个让读者想翻下一章的钩子"
    else:
        # 到没到回合软预算都不妨碍收章：素材够、钩子成立，就该收。
        can_close = True
        reason = "拍数够了，且章末有真钩子"

    return ChapterExitState(
        can_close=can_close,
        reason=reason,
        word_window=word_window,
        current_chars=int(current_chars),
        beats_total=int(beats_total),
        beats_needed=int(beats_needed),
        hook_ready=ready,
        hook_reasons=reasons,
        overrun=overrun or at_last_scene,
        short=not enough_material,
        used_scenes=int(used_scenes),
        scene_budget=int(scene_budget),
    )
