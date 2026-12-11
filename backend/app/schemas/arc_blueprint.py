"""Arc & Chapter Blueprint v3.0 数据模型定义。

每单元（Arc）为粒度规划，每章是一张**局面卡**（v4.0）：

* `scene_affordances`：摆在桌面上的物理要素（出口 / 契机 / 压迫 / 筹码），**无先后顺序**；
  锚点池从这里派生，导演台自己决定先碰哪一张。
* `waypoints`：住在这张局面卡里的「必须发生」子集，只表达**必要性**，
  **不表达顺序**（`order` 只为兼容旧数据保留，派生锚点时不再使用）。
* `word_window`：本章字数验收窗口。它和 `estimated_turns` 一起决定这一章什么时候收尾——
  `estimated_turns` 是软预算（回合数上限），不再单独决定「本章结束」。

旧版把每章写成 2~4 步有序路标 + 固定回合数，等于在建书期就把第 3 回合演什么写死了。
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator

#: 局面要素的类别。刻意只说「它可以被怎么用」，不说「它在第几步出现」。
AffordanceKind = Literal["exit", "opportunity", "pressure", "leverage"]

HookType = Literal[
    "cliffhanger",
    "reversal_reveal",
    "mystery_question",
    "emotional_punch",
    "anticipation",
]
ForeshadowOpType = Literal["plant", "reinforce", "reveal", "close"]


class ForeshadowOp(BaseModel):
    foreshadow_id: str
    action: ForeshadowOpType = "plant"
    note: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce_foreshadow_op(cls, v: Any) -> Any:
        if isinstance(v, str):
            v_clean = v.strip()
            return {"foreshadow_id": v_clean, "action": "plant", "note": v_clean}
        return v


#: 槽位的中文说法。模型经常不写 W1~W4 代号，而是把原则 9 里的描述抄进
#: contract_slots（实测："机制使用"、"代价兑现"、"再来一次的欲望"），Literal
#: 校验直接整份报废。这里按语义归一到代号——闸门本来也只关心"覆盖了哪个槽位"。
_SLOT_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("W2", ("机制", "金手指", "能力显形", "异象")),
    ("W3", ("代价", "选择", "付出", "失去")),
    ("W4", ("钩子", "倒计时", "悬念", "时间压力")),
    ("W1", ("威胁", "首屏", "坏结果", "危机")),
)


def _coerce_contract_slots(raw: Any) -> list[str]:
    """把模型给的槽位标注归一成 W1~W4；认不出的丢弃，而不是整份蓝图报废。"""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        token = item.strip()
        if not token:
            continue
        code = next((c for c in ("W1", "W2", "W3", "W4") if token.upper().startswith(c)), None)
        if code is None:
            code = next((c for c, words in _SLOT_ALIASES if any(w in token for w in words)), None)
        if code and code not in out:
            out.append(code)
    return out


class SceneAffordance(BaseModel):
    """舞台上的一个物理要素。

    与路标的分工：路标说「这一章必须发生什么」，要素说「这一章**可以**碰什么」。
    要素没有顺序、没有编号含义——`affordance_id` 只是引用标识。作者在第 1 回合就用掉
    出口是合法的，在第 4 回合才碰契机也是合法的；这是导演台存在的理由。
    """

    affordance_id: str = ""
    kind: AffordanceKind = "opportunity"
    label: str = Field(default="", max_length=60, description="一句话：这是什么")
    #: 它**为什么诱人 / 为什么危险**，以及作者碰到它时被迫做的选择。禁止写「第 N 回合」。
    detail: str = Field(default="", max_length=260)
    #: 真正触发它的条件（例如「主角跌倒、贴地掩护或搜索杂物时才露出」）。
    #: 留空表示随时可碰。
    trigger: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_affordance(cls, v: Any) -> Any:
        if isinstance(v, str):
            return {"label": v.strip(), "detail": v.strip()}
        if isinstance(v, dict):
            v = dict(v)
            v.setdefault("affordance_id", "")
            # 模型常把 kind 写成中文
            kind = str(v.get("kind") or "").strip().lower()
            mapping = {
                "出口": "exit",
                "契机": "opportunity",
                "机遇": "opportunity",
                "破局": "opportunity",
                "压迫": "pressure",
                "对手": "pressure",
                "筹码": "leverage",
                "底牌": "leverage",
            }
            if kind in mapping:
                v["kind"] = mapping[kind]
        return v


class WordWindow(BaseModel):
    """单章字数验收窗口（平台口径，含标点）。

    `min` 之前不切章：700 字达成局面直接收尾，发出去是一章 700 字的残章。
    `max` 之后必须收章：否则一章被水成两章的长度。
    """

    min: int = Field(default=1800, ge=800, le=6000)
    max: int = Field(default=3200, ge=1200, le=8000)
    #: 目标值；未给时取 min/max 中点。
    target: Optional[int] = None

    @model_validator(mode="after")
    def _check_window(self) -> "WordWindow":
        if self.max < self.min:
            raise ValueError(f"一字窗口 max({self.max}) 不能小于 min({self.min})")
        return self

    @property
    def effective_target(self) -> int:
        return int(self.target or round((self.min + self.max) / 2))


class ChapterWaypoint(BaseModel):
    waypoint_id: str
    #: 兼容旧数据：旧蓝图用它把路标排成 1→2→3→4 的剧本。v4.0 的局面卡里它不再有意义，
    #: 派生锚点时也不再用它排窗口（见 `derive_anchor_pool`）。
    order: int = Field(default=1, ge=1)
    #: 路标要写「一处岔口 + 它迫使人做的选择」，150 字经常装不下这句选择。
    objective: str = Field(min_length=4, max_length=200)
    tone_checkpoint: Optional[str] = None
    unlocks_timeline_guard: Optional[str] = None
    foreshadow_op: Optional[ForeshadowOp] = None
    #: 开篇三章契约槽位（v4.0）。W1 首屏威胁 / W2 机制显形 / W3 有代价的选择 / W4 带倒计时的钩子。
    #: 一个路标可承载多个槽位——waypoints 上限是 4，四个槽位各占一个会让第 1 章没有余量。
    contract_slots: list[Literal["W1", "W2", "W3", "W4"]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_waypoint_fields(cls, v: Any) -> Any:
        if isinstance(v, dict):
            fop = v.get("foreshadow_op")
            if isinstance(fop, str) and fop.strip():
                v = {
                    **v,
                    "foreshadow_op": {
                        "foreshadow_id": fop.strip(),
                        "action": "plant",
                        "note": fop.strip(),
                    },
                }
            if "contract_slots" in v:
                v = {**v, "contract_slots": _coerce_contract_slots(v.get("contract_slots"))}
        return v


class GravityPull(BaseModel):
    advance_thread_ids: list[str] = Field(default_factory=list)
    target_character_arc_stage_id: Optional[str] = None


class ExitHookSpec(BaseModel):
    hook_type: HookType
    hook_target: str


class ChapterBlueprint(BaseModel):
    chapter_no: int = Field(ge=1)
    working_title: str
    chapter_goal: str
    entry_premise: str
    active_conflict_and_pressure: str
    target_word_count: int = Field(default=2500, ge=1500, le=5000)
    #: 本章回合**软预算**（v4.0）：它只决定"最多再排几场"，不再单独决定"本章结束"。
    #: 真正的收尾判据见 `chapter_strategy.evaluate_exit`（字数窗口 + 钩子就绪）。
    estimated_turns: int = Field(default=3, ge=2, le=6)
    #: 字数验收窗口（v4.0）。旧蓝图没有它，收尾判定退回「回合数用完」。
    word_window: Optional[WordWindow] = None
    #: 局面卡：摆在桌面上的物理要素，无先后顺序（v4.0）。
    scene_affordances: list[SceneAffordance] = Field(default_factory=list)
    involved_character_ids: list[str] = Field(default_factory=list)
    #: 住在这张局面卡里的「必须发生」子集（0~4 条）。旧蓝图是 2~4 条有序路标。
    waypoints: list[ChapterWaypoint] = Field(default_factory=list, max_length=6)
    gravity_pull: GravityPull
    director_freedom_space: str
    exit_hook: ExitHookSpec
    #: 章型决定质量阈值：动作章不该被要求 35% 对白（v4.0）。
    chapter_type: Literal["action", "dialogue", "mixed"] = "mixed"
    #: L1 章级压力包（v4.0）。旧数据没有这个字段，允许为空。
    pressure: Optional[dict[str, Any]] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_chapter_blueprint(cls, data: Any) -> Any:
        if isinstance(data, dict):
            wps = data.get("waypoints")
            if isinstance(wps, dict):
                # 兼容模型输出嵌套字典格式: {"wp_1_1": {...}, ...}
                data = dict(data)
                data["waypoints"] = list(wps.values())
        return data

    @model_validator(mode="after")
    def validate_waypoint_orders(self):
        # v4.0：路标只表达「必须发生」，不表达顺序。`order` 依次重排而不是报错——
        # 为一条旧字段让整份蓝图作废，等于继续用旧规则卡新产物。
        for i, wp in enumerate(self.waypoints, start=1):
            if wp.order != i:
                object.__setattr__(wp, "order", i)
        objs = [w.objective for w in self.waypoints]
        if len(set(objs)) != len(objs):
            raise ValueError(f"第 {self.chapter_no} 章 waypoints 存在重复条目")
        return self

    @property
    def has_affordances(self) -> bool:
        return bool(self.scene_affordances)

    @property
    def effective_word_window(self) -> WordWindow:
        """本章字数窗口。旧蓝图没有显式窗口时按目标字数推一个。"""
        if self.word_window is not None:
            return self.word_window
        target = int(self.target_word_count or 2500)
        low = int(round(target * 0.75))
        high = int(round(target * 1.2))
        return WordWindow(min=max(800, low), max=max(low + 200, high), target=target)


class ForeshadowWindowSpec(BaseModel):
    foreshadow_id: str
    description: str
    plant_by_chapter: int = Field(ge=1)
    no_reveal_before_chapter: Optional[int] = None
    close_by_chapter: Optional[int] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_foreshadow_id(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if "foreshadow_id" not in data and "id" in data:
                data["foreshadow_id"] = data["id"]
            if data.get("no_reveal_before_chapter") is None:
                plant = data.get("plant_by_chapter") or 1
                try:
                    data["no_reveal_before_chapter"] = int(plant) + 1
                except (ValueError, TypeError):
                    data["no_reveal_before_chapter"] = 2
        return data


class ArcBlueprintV3(BaseModel):
    blueprint_version: Literal["3.0"] = "3.0"
    lifecycle_status: Literal["draft", "confirmed"] = "draft"
    target_arc_id: str = "arc_01"
    volume_no: int = 1
    arc_summary: str
    foreshadow_windows: list[ForeshadowWindowSpec] = Field(default_factory=list)
    chapters: list[ChapterBlueprint] = Field(min_length=1)
    #: 降级交付说明。非空表示这份蓝图是「带着已知缺陷交出去的」——页面上必须显示。
    #: 2026-11-25：压力包闸门原来直接 422，作者等 9 分钟拿到一句「请点击重新生成」，
    #: 点一次错一次。改成降级交付后，这里就是那条必须让作者看见的话。
    warnings: list[str] = Field(default_factory=list)
