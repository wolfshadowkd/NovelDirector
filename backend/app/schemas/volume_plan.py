"""卷结构与第一卷章节骨架（Volume Plan v1）。

为什么需要它：架构（Architecture）只到「全书 + 单元剧情弧」，蓝图（Arc Blueprint）
只到「第 1 单元的前 3 章」。两者之间缺一层——**全书共几卷、每卷要干什么、
第一卷剩下的章怎么排**。没有这一层，导演台每一回合都只能看见眼前这一章，
写下去就容易漂；作者也没法回答「第 12 章大概在哪」。

这一层刻意只给方向，不给情节：
- 卷：目标 / 核心冲突 / 包含哪些弧 / 收束时的世界状态；
- 章：一句话目标 + 核心冲突 + 属于哪个弧。
具体场景、对峙走位、台词仍归导演台，这里越界就会把导演台变成抄写员。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


class VolumePlanItem(BaseModel):
    """一卷。"""

    volume_no: int = Field(ge=1, le=20)
    title: str = Field(min_length=2, max_length=60)
    #: 这一卷要让故事走到哪里（战略目标，不是情节清单）。
    goal: str = Field(min_length=4, max_length=300)
    #: 这一卷最主要的对抗张力，一句话。
    central_conflict: str = Field(min_length=4, max_length=300)
    #: 本卷包含的单元剧情弧，必须引用 Architecture.story_arcs.arc_id。
    arc_ids: list[str] = Field(default_factory=list)
    #: 章节区间，写成 "1-30" 这种形式，供前端展示与后续校验。
    chapter_range: str = ""
    #: 本卷结束时世界/主角必须发生的变化。下一卷的起点就是它。
    exit_state: str = Field(default="", max_length=300)


class ChapterStub(BaseModel):
    """第一卷里「还没细纲」的章节骨架。一句话，不写场景。"""

    chapter_no: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=60)
    goal: str = Field(min_length=2, max_length=200)
    #: 这一章的主要阻力，用于导演台选牌时对齐。
    conflict: str = Field(default="", max_length=200)
    #: 属于哪个弧（可为空：过渡章可以不属于任何单元）。
    arc_id: str = ""


class VolumePlanDocument(BaseModel):
    schema_version: str = "1.0"
    volumes: list[VolumePlanItem] = Field(default_factory=list)
    volume_one_chapters: list[ChapterStub] = Field(default_factory=list)
    #: 作者需要知道的设计取舍（例如「第二卷故意放缓，为第三卷的反转蓄力」）。
    notes: str = ""

    @model_validator(mode="after")
    def validate_shape(self) -> "VolumePlanDocument":
        if not self.volumes:
            raise ValueError("至少需要一卷")
        if len(self.volumes) > 12:
            raise ValueError(f"卷数 {len(self.volumes)} 超过上限 12")
        numbers = [v.volume_no for v in self.volumes]
        if numbers != list(range(1, len(numbers) + 1)):
            raise ValueError(f"卷号必须从 1 连续递增，当前为 {numbers}")

        seen: dict[str, int] = {}
        for vol in self.volumes:
            for arc_id in vol.arc_ids:
                if arc_id in seen:
                    raise ValueError(
                        f"弧 {arc_id} 同时出现在第 {seen[arc_id]} 卷与第 {vol.volume_no} 卷"
                    )
                seen[arc_id] = vol.volume_no

        if self.volume_one_chapters:
            chapters = [c.chapter_no for c in self.volume_one_chapters]
            if chapters != sorted(set(chapters)):
                raise ValueError(f"章节骨架的章号必须严格递增且不重复，当前为 {chapters}")
        return self


def arc_ids_of(architecture: Any) -> set[str]:
    """架构里所有合法的 arc_id。校验与兜底都要用。"""
    arcs = []
    if isinstance(architecture, dict):
        arcs = architecture.get("story_arcs") or []
    else:
        arcs = getattr(architecture, "story_arcs", None) or []
    ids: set[str] = set()
    for arc in arcs:
        if isinstance(arc, dict):
            if arc.get("arc_id"):
                ids.add(str(arc["arc_id"]))
        else:
            arc_id = getattr(arc, "arc_id", None)
            if arc_id:
                ids.add(str(arc_id))
    return ids
