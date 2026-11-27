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
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator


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
    scene_budget: int = Field(default=3, ge=2, le=6, description="本章场景数")
    scene_slots: list[SceneSlot] = Field(default_factory=list)
    hook_target: str = Field(default="", description="章末钩子要指向什么")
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
    open_anchor_ids: list[str] = Field(default_factory=list)
    due_anchor_ids: list[str] = Field(default_factory=list)
    missed_anchor_ids: list[str] = Field(default_factory=list)
    remaining_anchor_ids: list[str] = Field(default_factory=list)
    note: str = ""

    @property
    def requirement(self) -> str:
        """给模型看的一句话硬约束。"""
        if self.mode == "free":
            return "余量充足：三个方案可以自由探索，但不要越位演后面场次的功能。"
        if self.mode == "advance":
            return (
                "余量只剩 1 场：三个方案里**至少有一个**必须在本场推进一个剩余锚点，"
                "否则本章收不住。"
            )
        return (
            "本场是本章最后一场：**三个方案都必须**落地至少一个剩余锚点，"
            "并且以本章钩子收尾。"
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
    if slack <= 0:
        mode: ConvergenceMode = "converge"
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
        open_anchor_ids=[s.anchor_id for s in states if s.status == "open"],
        due_anchor_ids=[s.anchor_id for s in states if s.status == "due"],
        missed_anchor_ids=[s.anchor_id for s in states if s.status == "missed"],
        remaining_anchor_ids=[s.anchor_id for s in states if s.is_remaining],
        note=(
            f"第 {next_scene}/{strategy.scene_budget} 场，余量 {max(0, slack)} 场"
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
