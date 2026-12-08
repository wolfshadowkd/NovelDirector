"""开局镜头（OpeningShot）—— 建书第 3 步：故事从哪一刻切入。

## 这是什么

以已确认的 Kernel 为**不变底座**，给出 3 个**节奏截然不同**的开局镜头，
供作者挑选「故事从第一秒起让读者看到什么」。

一张镜头只有四件事：

* `when`   切入时刻（「停电后第 3 分钟」）
* `preview` 第一画面（≤60 字，读者睁眼看到的那一格）
* `pacing_gain` / `pacing_cost` 这个节奏换来什么、要付什么代价

## 为什么不再写「完整开局卡」

旧版候选卡带着舞台、在场配角、主角持物、局部规矩等十来个字段——那已经是一份
缩写的 Bible，而 Bible 骨架本来就要编这些东西。候选里编一遍、骨架里再编一遍，
既互相打脸，也让作者在「选从哪一刻开始」时被迫比对一堆陌生配角。

镜头只负责回答「从哪一刻开始」；人物、地点、规矩全部交给 Bible 骨架。
镜头文本会整段喂进 Bible 提示词当硬约束，所以画面里出现的人与地，骨架必须承接。

## 数据归属

选定（或作者手写一句）后由 `POST /opening/pack` 一次性生成 Bible 骨架 + Genesis：

* Bible → `bibles` / `bible_*` 各表（照旧）
* Genesis → `projects.genesis`（照旧）
* 选中的镜头 / 作者原话 → `projects.opening_conditions`

不新增任何数据结构。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

#: 三个候选沿哪条轴变化：
#: * `stage`    创意宽泛 → 三个完全不同的开场场景
#: * `position` 创意已限定舞台 → 同一场景里三种不同的切入时刻/方式
#: * `manual`   作者自己写了一句 → 只有一个镜头
VariationAxis = Literal["stage", "position", "manual"]


class OpeningShot(BaseModel):
    """一个开局镜头：只回答「故事从哪一刻、以什么画面开始」。"""

    option_id: str = Field(default="A", max_length=8)
    #: 切入时刻，如「灾变发生后的第 3 分钟」「婚礼进行到一半时」。
    when: str = Field(default="", max_length=40)
    #: 第一画面：读者睁眼看到的那一格。不超过 60 字，不写后续。
    preview: str = Field(max_length=60)
    #: 这个节奏换来什么（例如「第一句就是危险，读者立刻紧张」）。
    pacing_gain: str = Field(default="", max_length=80)
    #: 这个节奏要付什么代价（例如「读者还不认识任何人，全靠画面硬拉」）。
    pacing_cost: str = Field(default="", max_length=80)
    is_recommended: bool = False


class OpeningProposal(BaseModel):
    """第 3 步的产出：一组节奏不同的开局镜头。"""

    opening_conditions_version: str = "4.0"
    variation_axis: VariationAxis = "stage"
    options: list[OpeningShot] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _validate_options(self):
        ids = [o.option_id for o in self.options]
        if len(set(ids)) != len(ids):
            raise ValueError("option_id 不能重复")

        # 单个镜头（作者手写）没有「可比性」问题，固定算推荐。
        if len(self.options) == 1:
            self.options[0].is_recommended = True
            return self

        if sum(1 for o in self.options if o.is_recommended) != 1:
            raise ValueError("多个候选时必须恰好有 1 个推荐开局")
        if self.variation_axis == "stage" and len({o.preview for o in self.options}) != len(
            self.options
        ):
            raise ValueError("variation_axis=stage 时每个候选的第一画面必须不同")
        return self


class OpeningSelection(BaseModel):
    """落 `projects.opening_conditions` 的那一份：镜头 + 选中项 + 是否确认。"""

    opening_conditions_version: str = "4.0"
    variation_axis: VariationAxis = "stage"
    options: list[OpeningShot] = Field(default_factory=list)
    chosen_option_id: str = ""
    #: 作者自己写的那一句（走手写入口时非空）。它本身就是一个镜头。
    manual_opening: str = ""
    confirmed: bool = False

    def chosen(self) -> OpeningShot | None:
        for opt in self.options:
            if opt.option_id == self.chosen_option_id:
                return opt
        return self.options[0] if self.options else None


class OpeningConditionsView(BaseModel):
    """`GET /opening` 的返回：给界面看的选中镜头。"""

    selection: OpeningSelection | None = None
    chosen: OpeningShot | None = None
    confirmed: bool = False


class OpeningProposalResponse(BaseModel):
    """`POST /opening/options` 的返回。**不落库**。"""

    proposal: OpeningProposal
    source: Literal["model", "fallback"] = "model"
    problems: list[dict[str, str]] = Field(default_factory=list)


def document_summary(selection: OpeningSelection) -> dict[str, Any]:
    chosen = selection.chosen()
    return {
        "chosen": chosen.option_id if chosen else "",
        "preview": chosen.preview if chosen else "",
        "when": chosen.when if chosen else "",
        "variation_axis": selection.variation_axis,
        "options": len(selection.options),
        "confirmed": selection.confirmed,
    }
