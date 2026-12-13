"""三层压力体系的数据模型（v4.0，P0-2）。

原方案让 `StoryPressure` 跑一次、产出一份"可被场景直接消耗的冲突素材"文档。
那其实把**法则**当成了**情节**，会在三个地方失效：

    耗尽      1 个对手 + 1 个倒计时 + 3 条代价，一个 3 回合的章就用完了
    粒度错配  L0 写"感染者靠听觉定位"（规则），Director 需要"感染者从冷柜后
              绕出来堵住唯一出口"（实例）——规则不能直接演，中间少一层翻译
    无法记账  不知道哪些素材已被消耗，就既不能防重复，也无法判断"该升级了"

所以拆成三层，每层的生产者与频率都不同：

    L0  PressureCanon    1 次/书（或每卷）   这个世界怎么杀人
    L1  ChapterPressure  1 次/arc           这一章有什么牌可打
    L2  TurnPressure     复用 Director 调用  这一拍打哪张牌

关键在 `spent`（消耗账）与 `escalation_ladder`（升级阶梯）：牌打完了必须升级，
不能重复。重复就是"空罐演两次"在压力层的翻版。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "KillRule",
    "Antagonist",
    "Clock",
    "ClockState",
    "CostEntry",
    "EscalationStep",
    "PressureCanon",
    "SpentMaterial",
    "ChapterPressure",
    "PressureExhausted",
]


class KillRule(BaseModel):
    """这个世界杀人的方式。必须具体到可以拍出来。"""

    model_config = ConfigDict(extra="ignore")

    rule_id: str = ""
    threat: str = Field(description="具名威胁：必须能指认、能说出口，不是抽象的危险感")
    how_it_kills: str = Field(description="致死/致败机制，具体到时序：先发生什么，再发生什么")
    how_to_survive: str = Field(description="规避手段，主角在当下条件里真的能用")
    tell: str = Field(description="预警信号，可直接写成感官细节：读者先看到、听到或闻到什么")

    @property
    def key(self) -> str:
        return self.rule_id or self.threat


class Antagonist(BaseModel):
    """对手。必须具名、有欲望、有手段池、有弱点——它和主角抢同一个东西。"""

    model_config = ConfigDict(extra="ignore")

    antagonist_id: str
    name: str = Field(description="必须具名，禁止「黑影」「神秘组织」")
    want: str = Field(description="它要什么，且与主角目标冲突")
    method_pool: list[str] = Field(
        default_factory=list,
        description="它惯用的 2~3 种手段（进 Director 的组合矩阵）",
    )
    resource: str = Field(default="", description="它凭什么做得到：人手 / 手段 / 资源 / 情报")
    weakness: str = Field(default="", description="主角可以打的地方")
    #: 解决后的失衡后果。
    #:
    #: 这个对手被击败 / 绕过后，世界不会"安静下来"——它压着的东西会翻上来，
    #: 或者它上面的东西会下来查账。没有这一条，第一关打完就只能硬刷新敌人，
    #: 读起来就是"打地鼠"。
    #:
    #: 写成「什么被打破了 → 谁/什么会因此出现」，必须具体到能当下一章的压力源。
    aftermath_hook: str = Field(
        default="",
        description="它倒下或绕过后必然出现的失衡后果（具体到下一位压力来源）",
    )
    #: 它属于 / 受制于谁。可以是 Bible 里 inactive 的上位势力 id，也可以是本名册中的对手 id。
    #: 用于在它倒下后挑选 aftermath_hook，也用于避免"凭空冒出新组织"。
    patron_id: str = Field(default="", description="它背后的上位存在 id（可留空）")


class Clock(BaseModel):
    """倒计时。必须有可见的显示方式，到期必须是坏结果。"""

    model_config = ConfigDict(extra="ignore")

    clock_id: str
    name: str = Field(description="倒计时名称：必须绑定本书世界里的一个具体条件，不是一个抽象气氛")
    total_hours: float = Field(gt=0, description="从满值到归零的小时数")
    visible_signal: str = Field(description="读者怎么看到它在走：一个可感知的指标在逐步恶化")
    on_expire: str = Field(description="到期发生什么坏结果，必须是具体的")


class ClockState(BaseModel):
    """某一章里这只钟的当前状态（L1 携带，回合推进时递减）。"""

    model_config = ConfigDict(extra="ignore")

    clock_id: str = ""
    name: str = ""
    remaining: float = 0.0
    visible_signal: str = ""
    on_expire: str = ""

    def snapshot(self) -> str:
        return f"{self.name}（剩 {self.remaining:g} 小时；信号：{self.visible_signal}）"


class CostEntry(BaseModel):
    """代价。不可逆才有重量——「失去记忆」不够，「忘记最重要那个人的名字」才够。"""

    model_config = ConfigDict(extra="ignore")

    cost_id: str = ""
    action: str = Field(description="触发场景：使用机制 / 救人 / 撒谎")
    cost: str = Field(description="付出什么，具体到可以拍出来")
    irreversible: bool = False
    source: Literal["mechanism", "social", "physical"] = "mechanism"

    @property
    def key(self) -> str:
        return self.cost_id or self.action


class EscalationStep(BaseModel):
    """压力不足时按序启用的升级步骤。在 L1 里就定好，不让模型临场发明。"""

    model_config = ConfigDict(extra="ignore")

    level: int = 1
    trigger: str = Field(description="什么时候启用：本章可用代价耗尽")
    new_pressure: str = Field(description="新增什么压力：某个已点明的时限被迫提前")
    new_cost: str = Field(description="同时新增哪条代价：失去一件已经到手的东西")


class PressureCanon(BaseModel):
    """L0：全书的压力法则。**不放任何具体情节。**

    凡是"某一章发生了什么"，一律不进这里。
    """

    model_config = ConfigDict(extra="ignore")

    genre_kill_rules: list[KillRule] = Field(default_factory=list, description="≥2 条")
    antagonists: list[Antagonist] = Field(default_factory=list, description="≥2 个")
    clock_pool: list[Clock] = Field(default_factory=list, description="≥2 只，轮换使用")
    active_clock_id: str = ""
    cost_table: list[CostEntry] = Field(default_factory=list, description="≥3 条")
    #: 只引用 Bible.locations[].location_id，不重新定义地点（§18-B1：双真相源会漂移）
    location_refs: list[str] = Field(default_factory=list)
    #: Bible 里没有的两项：这里有多危险、有什么可复用的感官锚点
    location_notes: dict[str, str] = Field(default_factory=dict)
    escalation_ladder: list[EscalationStep] = Field(default_factory=list, description="≥2 级")

    def antagonist(self, antagonist_id: str) -> Antagonist | None:
        return next((a for a in self.antagonists if a.antagonist_id == antagonist_id), None)

    def clock(self, clock_id: str) -> Clock | None:
        return next((c for c in self.clock_pool if c.clock_id == clock_id), None)

    def active_clock(self) -> Clock | None:
        return self.clock(self.active_clock_id) or (self.clock_pool[0] if self.clock_pool else None)


class SpentMaterial(BaseModel):
    """已经打过的牌。三元组是判重单位。"""

    model_config = ConfigDict(extra="ignore")

    turn_no: int
    actor: str
    method: str
    cost: str
    #: 代价表里的 id。模型写进 `cost_paid.cost` 的是它自己那句话，和代价表文案
    #: 永远不是同一个字符串——只按文本判重，同一张牌每回合都能再打一遍。
    #: 旧数据没有这个字段，按文本比即可。
    cost_id: str = ""
    escalated: bool = False


class ChapterPressure(BaseModel):
    """L1：本章的压力包。随 ChapterBlueprint 一起存进 plan_snapshot。"""

    model_config = ConfigDict(extra="ignore")

    chapter_no: int
    active_antagonist_id: str = ""
    antagonist_intent: str = Field(default="", description="本章它要达成什么")
    clock_state: ClockState = Field(default_factory=ClockState)
    available_costs: list[CostEntry] = Field(default_factory=list, description="本章可用的 2~3 条")
    #: 已废弃：旧版要求"本章必须出现的 ≥3 个具体物"，CTA 检查项 C7 按它要求正文
    #: 至少出现 2 个。写手于是不管作者怎么走，都像做完形填空一样硬把这几样东西
    #: 塞进正文。道具现在只属于 `scene_affordances`（可以碰，不碰也合法），
    #: 这里保留空数组只为让旧快照仍能解析。
    required_material: list[str] = Field(default_factory=list)
    escalation_ladder: list[EscalationStep] = Field(default_factory=list)
    spent: list[SpentMaterial] = Field(default_factory=list)
    expired_clocks: list[str] = Field(
        default_factory=list,
        description="已到期的钟。ChapterStateCommitter 据此确认「倒计时确实兑现了」，而不是悄悄续期",
    )

    def is_spent(self, actor: str, method: str, cost: str, cost_id: str = "") -> bool:
        """这张牌是不是已经打过。

        优先按 `cost_id` 比，文本只作兜底（旧账本没有 id）。只比文本是不够的：
        Director 写进 `cost_paid.cost` 的是它自己那句话，而代价表里存的是另一句
        话，两边永远对不上——于是同一张牌可以每回合重复打，"不许重复"形同虚设。

        `actor` / `method` 传 `"*"` 表示该维不限制（"谁打的都算打过这张代价"）。
        """
        for s in self.spent:
            if actor and actor != "*" and s.actor != actor:
                continue
            if method and method != "*" and s.method != method:
                continue
            if cost_id and s.cost_id and s.cost_id == cost_id:
                return True
            if cost and s.cost == cost:
                return True
        return False


class PressureExhausted(RuntimeError):
    """牌打完了、阶梯也用完了。

    这不是模型问题，是可观测的工程事件：该重出本章压力包了
    （`POST /chapters/{id}/pressure/regenerate`），而不是让 Director 硬编或重复。
    """

    def __init__(self, message: str, *, chapter_no: int | None = None) -> None:
        super().__init__(message)
        self.chapter_no = chapter_no
