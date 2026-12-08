"""开局 t=0 提案与已选开局卡（OpeningProposal）。

## 这是什么

Step 2A：以已确认的 Kernel 为**不变底座**，给出 3 个**平行**的 t=0 初始局面供
作者挑选。它们不是同一条时间轴上的三个切点，而是同一个主角、同一套核心机制
下的三个「第 1 秒」：只描述 t=0 的画面与眼前的第一冲突，不写任何后续大纲。

## 为什么没有时间轴

旧版让模型先排 M1..Mn 的因果时间轴，再把开局切成「已发生前缀 + 未发生后缀」。
时间轴是作者从没要求过的中间物，而且它逼着三个候选必须落在同一条线上——那样
就选不出「三个不同舞台」这种真正有差异的开局。

现在「哪些事还没发生」不再靠枚举，而靠**闭合声明**：`scope` 明说「卡外的人、
物、信息一律视为不存在或未发生」。Genesis 侧再用「在场一致性」校验兜住——
卡上写明的事实必须逐项对上，卡外的东西不许凭空出现。

## 数据归属

选定后由 `POST /onboarding/opening/pack` 一次性生成 Bible 骨架 + Genesis：

* Bible → `bibles` / `bible_*` 各表（照旧）
* Genesis → `projects.genesis`（照旧）
* 选中的那张 t=0 卡 → `projects.opening_conditions`

不新增任何数据结构。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

#: 每张 t=0 卡的闭合声明。没有时间轴之后，这是「卡外一律未发生」的唯一依据。
DEFAULT_T0_SCOPE = "本卡即 t=0 的全部事实；卡外的人、物、信息一律视为不存在或未发生。"

#: 三个候选沿哪条轴变化：
#: * `stage`    创意宽泛 → 换舞台（鬼宅 / 末班公交 / 灵堂）
#: * `position` 创意已限定舞台 → 同一舞台下换主角的初始处境
#: * `manual`   作者自己写了开局 → 只产一张卡
VariationAxis = Literal["stage", "position", "manual"]


class T0Stage(BaseModel):
    """开局舞台：这一刻人在哪里、那地方按什么规矩运转。"""

    location: str = Field(max_length=60, description="具象地名，如「维多利亚活体鬼宅·门厅」")
    era: str = Field(default="", max_length=40, description="时代/世界层，如「维多利亚」「现代都市」")
    local_rules: list[str] = Field(
        default_factory=list,
        description="这个舞台此刻正在生效的局部规矩（2~3 条），如「主人问话必须答」",
    )


class T0Protagonist(BaseModel):
    """主角此刻的处境。

    **不写名字**：名字要到 Bible 阶段才定。这里只用「主角」指代，靠 `position`
    说清他是谁、在哪、在干什么，避免「卡里叫林晚、Bible 里叫陆鸣」。
    """

    position: str = Field(default="", max_length=120, description="此刻所处位置与身份位置")
    condition: str = Field(default="", max_length=120, description="此刻的身体/心理/处境状态")
    holding: list[str] = Field(default_factory=list, description="此刻手里/身上有什么")
    knows: list[str] = Field(default_factory=list, description="此刻已经知道的事实（不含谜底）")


class T0Character(BaseModel):
    """此刻在场的配角。名字必须沿用 Kernel / 作者原创意里已出现的名字。"""

    name: str = Field(max_length=40)
    position: str = Field(default="", max_length=120)
    condition: str = Field(default="", max_length=120)
    holding: list[str] = Field(default_factory=list)


class OpeningOption(BaseModel):
    """一个平行的 t=0 初始局面。"""

    option_id: str = Field(default="A", max_length=8)
    label: str = Field(max_length=40, description="20 字以内，用本作具体场景定位这张卡")
    stage: T0Stage
    protagonist: T0Protagonist = Field(default_factory=T0Protagonist)
    on_stage: list[T0Character] = Field(default_factory=list, description="此刻在场的配角")
    immediate_pressure: str = Field(
        default="", max_length=160, description="此刻正在逼近的压力/倒计时"
    )
    first_conflict: str = Field(
        default="", max_length=200, description="眼前正在发生的第一个冲突"
    )
    is_recommended: bool = False
    scope: str = DEFAULT_T0_SCOPE


class OpeningProposal(BaseModel):
    """Step 2A 的产出：一组平行 t=0 候选。"""

    opening_conditions_version: str = "3.0"
    variation_axis: VariationAxis = "stage"
    options: list[OpeningOption] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _validate_axis(self):
        ids = [o.option_id for o in self.options]
        if len(set(ids)) != len(ids):
            raise ValueError("option_id 不能重复")

        # 单张卡（手动输入）没有「可比性」问题，不要求推荐位与舞台约束。
        if len(self.options) == 1:
            self.options[0].is_recommended = True
            return self

        if sum(1 for o in self.options if o.is_recommended) != 1:
            raise ValueError("多个候选时必须恰好有 1 个推荐开局")

        locations = [o.stage.location.strip() for o in self.options]
        if self.variation_axis == "stage" and len(set(locations)) != len(locations):
            raise ValueError("variation_axis=stage 时每个候选必须落在不同舞台")
        if self.variation_axis == "position" and len(set(locations)) != 1:
            raise ValueError("variation_axis=position 时所有候选必须共享同一舞台")
        return self


class OpeningSelection(BaseModel):
    """落 `projects.opening_conditions` 的那一份：候选 + 选中项 + 是否确认。"""

    opening_conditions_version: str = "3.0"
    variation_axis: VariationAxis = "stage"
    options: list[OpeningOption] = Field(default_factory=list)
    chosen_option_id: str = ""
    manual_opening: str = ""
    confirmed: bool = False

    def chosen(self) -> OpeningOption | None:
        for opt in self.options:
            if opt.option_id == self.chosen_option_id:
                return opt
        return self.options[0] if self.options else None


class OpeningConditionsView(BaseModel):
    """`GET /opening` 的返回：给界面看的选中卡。"""

    selection: OpeningSelection | None = None
    chosen: OpeningOption | None = None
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
        "label": chosen.label if chosen else "",
        "variation_axis": selection.variation_axis,
        "options": len(selection.options),
        "confirmed": selection.confirmed,
    }
