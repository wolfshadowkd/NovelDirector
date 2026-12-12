"""卷级升级阶梯（Volume Ladder v2）。

为什么需要它：架构只到「全书 + 1 条当前幕 + 3~4 条升级层级」，蓝图只到「当前
这一幕的下一章」。中间缺一层——**全书分几阶、每阶换到什么舞台、什么状态算走完
这一阶**。没有这一层，导演台每一回合只能看见眼前这一章，80 万字长篇容易变成
「在一个地图里无限打地鼠」，作者也没法回答「现在大概走到全书哪个阶段」。

## v2 与 v1 的区别：卷不再是「装弧的盒子」

v1 要求模型在建书期就把「每卷包含 arc_01~arc_04」「第 1-30 章」写死，并且预排
第一卷 6~12 章的章节骨架。实测的后果不是注水，是**假的确定性**：这三个字段没有
任何运行时逻辑读取（导演台按章现场排），作者却以为自己有一份排到第 30 章的计划。

v2 把它们全部删掉，只留四个战略字段 + 一个软预算：

- 卷是**容器**，不是清单。装哪些幕、多少章，等这一卷真的写完才知道；
- 幕（`story_arcs`）由架构给阶梯、由导演台在幕间抬上来，卷不预分配；
- `chapter_range` 这类章号一律不写：封卷那一刻的 `chapters` 实际范围才是事实。

## 只给方向，不给情节

`arena` / `goal` / `central_conflict` / `exit_criteria` 都停在「这一阶要什么局面」。
具体场景、对峙、台词归导演台；这里一旦开始写情节，导演台就退化成抄写员。
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class VolumeBudget(BaseModel):
    """一卷的软章数预算。

    只用来调节奏：低于 `min_chapters` 时即使毕业条件满足也先补一个收束幕，
    逼近 `max_chapters` 时把下一幕强制定性为卷末总爆发。**不是**章号区间，
    也不进任何硬闸门——真正封卷只看毕业条件。
    """

    min_chapters: int = Field(default=20, ge=5, le=200)
    max_chapters: int = Field(default=60, ge=10, le=400)

    @model_validator(mode="after")
    def validate_order(self) -> "VolumeBudget":
        if self.min_chapters >= self.max_chapters:
            raise ValueError(
                f"章数预算 min({self.min_chapters}) 必须小于 max({self.max_chapters})"
            )
        return self

    @property
    def climax_threshold(self) -> int:
        """到这一章还没毕业，就该把下一幕写成卷末总爆发（75% 处）。"""
        return max(self.min_chapters, int(round(self.max_chapters * 0.75)))


class VolumePlanItem(BaseModel):
    """一阶（准卷）。四个战略字段 + 一个软预算，没有幕清单、没有章号。"""

    volume_no: int = Field(ge=1, le=20)
    #: 工作卷名。封卷时可按真实剧情改成正式卷名。
    title: str = Field(min_length=2, max_length=60)
    #: 舞台与焦点：这一阶在哪打、主要对手/势力是谁。换地图就是换这一项。
    arena: str = Field(default="", max_length=200)
    #: 这一阶要把故事推到哪（战略目标，不是情节清单）。
    goal: str = Field(min_length=4, max_length=300)
    #: 这一阶最主要的对抗张力，一句话。
    central_conflict: str = Field(min_length=4, max_length=300)
    #: 毕业条件：**状态级**，满足即封卷。写「什么状态算走完」，不写章号、不写情节。
    exit_criteria: list[str] = Field(default_factory=list)
    #: 封卷后世界/主角必须变成什么样。下一阶的起点就是它。
    exit_state: str = Field(default="", max_length=300)
    #: 软章数预算，只调节奏。
    soft_chapter_budget: VolumeBudget = Field(default_factory=VolumeBudget)


class VolumePlanDocument(BaseModel):
    schema_version: str = "2.0"
    volumes: list[VolumePlanItem] = Field(default_factory=list)
    #: 作者需要知道的设计取舍（例如「第二阶故意放缓，为第三阶的反转蓄力」）。
    notes: str = ""

    @model_validator(mode="after")
    def validate_shape(self) -> "VolumePlanDocument":
        if not self.volumes:
            raise ValueError("至少需要一阶")
        if len(self.volumes) > 12:
            raise ValueError(f"阶数 {len(self.volumes)} 超过上限 12")
        numbers = [v.volume_no for v in self.volumes]
        if numbers != list(range(1, len(numbers) + 1)):
            raise ValueError(f"阶号必须从 1 连续递增，当前为 {numbers}")
        return self


def ladder_rows(document: VolumePlanDocument) -> list[dict[str, object]]:
    """把文档摊平成写进 `projects.volume_ladder` 的阶梯。

    阶梯是**设计**，`goals(level='volume')` 是**运行时事实**：建书只物化第一阶，
    之后每封一卷才从阶梯里抬下一阶。两者分开存，是为了让「作者改了阶梯」不会
    回头篡改已经封好的卷。
    """
    rows: list[dict[str, object]] = []
    for item in document.volumes:
        rows.append(
            {
                "volume_no": item.volume_no,
                "title": item.title,
                "arena": item.arena,
                "goal": item.goal,
                "central_conflict": item.central_conflict,
                "exit_criteria": list(item.exit_criteria),
                "exit_state": item.exit_state,
                "soft_chapter_budget": {
                    "min_chapters": item.soft_chapter_budget.min_chapters,
                    "max_chapters": item.soft_chapter_budget.max_chapters,
                },
            }
        )
    return rows
