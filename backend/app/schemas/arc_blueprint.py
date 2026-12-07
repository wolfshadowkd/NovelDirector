"""Arc & Chapter Blueprint v3.0 数据模型定义。

每单元（Arc）为粒度规划，每章包含 2~4 个动态回合（Turns）、2~4 个有序路标（Waypoints）、
导演自由推演空间（director_freedom_space）与章末收敛钩子（exit_hook）。
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator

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


#: 槽位的中文说法。模型经常不写 W1~W4 代号，而是把原则 8 里的描述抄进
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


class ChapterWaypoint(BaseModel):
    waypoint_id: str
    order: int = Field(ge=1)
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
    estimated_turns: int = Field(default=3, ge=2, le=4)  # 动态 2~4 回合，废除固定 7 Beat
    involved_character_ids: list[str] = Field(default_factory=list)
    waypoints: list[ChapterWaypoint] = Field(min_length=2, max_length=4)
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
        expected = list(range(1, len(self.waypoints) + 1))
        if [w.order for w in self.waypoints] != expected:
            raise ValueError(f"第 {self.chapter_no} 章 waypoints 的 order 必须从 1 连续递增")
        objs = [w.objective for w in self.waypoints]
        if len(set(objs)) != len(objs):
            raise ValueError(f"第 {self.chapter_no} 章 waypoints 存在重复条目")
        return self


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
