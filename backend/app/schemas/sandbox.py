"""沙盒舞台数据模型（v5.0）。

交互式共创不规划「第几章发生什么」，只规划「现在场上有什么局势」。沙盒就是
那个局势：一个走不出去的舞台、一个客观的出口条件、几只想抢同一个东西的势力、
一两只不等人就会到期的钟、几条可以被发现也可以被错过的线索，以及一组
条件驱动的触发器。

和上一代蓝图的区别：

    旧  ChapterBlueprint.waypoints   每章 2~4 个「必须发生」，导演负责把人赶过去
    新  Sandbox                       舞台不变，导演只负责在当前局势里找出不同代价的路

三种机制各管一件事：

    Clock   外部恶化：不等人，犹豫就到期，到期必须有可见的坏结果
    Trigger 状态阈值：条件满足才发生（「解说到 3 次 → 解锁 2 级」），不是章号驱动
    Clue    可发现也可错过：没发现的线索在换舞台时**转化**成新压力，不是报「未回收」
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SandboxStatus = Literal["active", "exited", "retired"]
ClockKind = Literal["countdown", "progress"]
TriggerSide = Literal["when", "then"]


class SandboxForce(BaseModel):
    """在场势力：只记欲望、行动法则与可被打的地方，不写生平履历。

    欲望是反制的依据——作者把主角引到通风管道，系统不需要把他拽回大厅，
    只需要问「笑面先生这时候想干什么」，然后让它按自己的欲望去堵。
    """

    model_config = ConfigDict(extra="ignore")

    force_id: str
    name: str = ""
    want: str = "它要什么（与主角目标冲突的那一份）"
    #: 行动法则：它遇到偏离常规的情况会怎么反应
    behavior: str = ""
    weakness: str = ""
    #: 引用 PressureCanon.antagonists[].antagonist_id；可空（纯环境势力）
    antagonist_ref: str = ""


class SandboxClock(BaseModel):
    """沙盒级持久时钟：跨章、跨回合保留。

    两种形态：
    - `countdown`：从 `total_steps` 开始往 0 走，到期兑现 `on_expire`。
      推进方式由 `ticks_on` 决定——「主角犹豫 / 回避核心冲突 / 浪费时间」
      才走一格，而不是按章平均分掉。
    - `progress`：从 0 往 `total_steps` 走，填满触发 `on_fill`
      （「这一层的恐惧循环被打破」这类推进度）。
    """

    model_config = ConfigDict(extra="ignore")

    clock_id: str
    name: str = ""
    kind: ClockKind = "countdown"
    total_steps: int = Field(default=4, ge=1, le=20)
    #: 当前进度：countdown 下是「还剩几格」，progress 下是「已填几格」。
    step: int = 0
    #: 读者怎么看到它在走：走廊灯每十分钟暗一格
    visible_signal: str = ""
    #: countdown 到期 / progress 填满时发生什么，必须是具体的坏（或好）结果
    on_expire: str = ""
    #: 哪些情况推进一格。导演台按这一拍的实际行动判断，不用章号骗进度。
    ticks_on: list[str] = Field(default_factory=list)
    #: 一次推进几格：犹豫一格，踩红线两格
    tick_amount: int = Field(default=1, ge=1, le=5)
    spent: bool = False
    #: 章定稿结算在这一章里已经走过几格（回合结算每拍已经走过了，不能重复扣）。
    #: 回合级结算不动它；章级结算走完累加，后面的章节由于它已满而不再扣。
    chapter_ticks: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _default_step(self) -> "SandboxClock":
        # countdown 从满格开始：0 == 没填过，读成「还没开始」而不是「已到期」。
        if self.kind == "countdown" and self.step == 0:
            self.step = self.total_steps
        return self

    @property
    def progress_label(self) -> str:
        if self.kind == "countdown":
            return f"{self.name}（剩 {self.step}/{self.total_steps}）"
        return f"{self.name}（{self.step}/{self.total_steps}）"


class SandboxClue(BaseModel):
    """线索：可被发现，也可被错过。

    没有「第几章必须揭示」。作者没查到它，它就在换舞台时转化成新压力；
    查到了，它解锁对应的秘密层级。`reveals` 只写「查到它会知道什么」，
    不规定它必须怎么被写进正文。
    """

    model_config = ConfigDict(extra="ignore")

    clue_id: str
    surface: str = "它看起来是什么（一个可以写进正文的可见异常）"
    reveals: str = "查到它会知道什么"
    discoverable_by: list[str] = Field(default_factory=list)
    found: bool = False
    converted_to: str = ""


class TriggerCondition(BaseModel):
    """触发器的两条式子：`when` 只看状态，`then` 只写状态变化。"""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["flag", "counter", "clue", "clock"] = "flag"
    key: str = ""
    op: Literal["eq", "gte", "lte", "has"] = "gte"
    value: Any = True


class SandboxTrigger(BaseModel):
    """状态阈值触发器：条件满足才发生，不是章号驱动。

    例：「解说成功次数 >= 3 且评分 >= 200 → 解锁 2 级面板机会」。
    由章节结算（`evaluate_triggers`）在每次状态推进后求值；`once=True`
    的只触发一次，避免每回合重复解锁同一条。
    """

    model_config = ConfigDict(extra="ignore")

    trigger_id: str
    name: str = ""
    when: list[TriggerCondition] = Field(default_factory=list)
    then: str = "条件满足时发生什么（状态变化 / 新压力 / 解锁线索）"
    once: bool = True
    fired: bool = False
    #: 已经触发过的回合，给页面显示「什么时候发生的」
    fired_at_turn: int = 0


class Sandbox(BaseModel):
    """一个沙盒舞台。"""

    model_config = ConfigDict(extra="ignore")

    sandbox_version: Literal["1.0"] = "1.0"
    id: str = ""
    project_id: str = ""
    branch_no: int = 1
    seq_no: int = 1
    name: str = ""
    #: 走不出去的物理/规则边界。防跑飞靠它，不靠「必须发生」。
    boundary: str = ""
    #: 满足什么客观条件才能进入下一舞台。可判定；留空表示开放沙盒。
    exit_condition: str = ""
    status: SandboxStatus = "active"
    active_forces: list[SandboxForce] = Field(default_factory=list)
    clocks: list[SandboxClock] = Field(default_factory=list)
    clue_pool: list[SandboxClue] = Field(default_factory=list)
    triggers: list[SandboxTrigger] = Field(default_factory=list)

    def force(self, force_id: str) -> SandboxForce | None:
        return next((f for f in self.active_forces if f.force_id == force_id), None)

    def clock(self, clock_id: str) -> SandboxClock | None:
        return next((c for c in self.clocks if c.clock_id == clock_id), None)

    def clue(self, clue_id: str) -> SandboxClue | None:
        return next((c for c in self.clue_pool if c.clue_id == clue_id), None)

    def running_clocks(self) -> list[SandboxClock]:
        return [c for c in self.clocks if not c.spent]

    def open_clues(self) -> list[SandboxClue]:
        return [c for c in self.clue_pool if not c.found and not c.converted_to]


__all__ = [
    "Sandbox",
    "SandboxClock",
    "SandboxClue",
    "SandboxForce",
    "SandboxStatus",
    "SandboxTrigger",
    "TriggerCondition",
]
