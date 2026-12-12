"""Narrative Architecture（叙事架构）的字段定义 —— 与设计文档 §2/§5 对齐。

这一步回答的是「故事由哪些叙事线构成、怎么互相推动、谜题怎么揭、最后必须兑现
什么」。它**不**回答「第几卷有几章」「某个场景怎么演」——那些是 Macro Planning
与 Scene Plan 的事。

## 三个阶段不许合并

    Contract  世界按什么规则运转       每条挂 judge，闸门可查
    Genesis   开局那一刻是什么样       冻结的 L0 状态
    Architecture  故事怎么走完         结构设计，可被否决、可重做

Architecture 是**设计**而不是**状态**：它不参与 `S_n = Genesis + Σ Delta_i`，
也不会进 `state_snapshots`。所以它存在 `projects.narrative_architecture`，
而不是快照里。

## 三层可信度必须分开写

设计文档 §三 定下两个正交的字段：

    status  confirmed / proposed / unknown      这一项算不算数
    source  user_input / derived / ai_inferred  这一项是谁说的

两者不可混用。把 AI 推断写成 `confirmed` 是最严重的错误——那等于把「AI 猜的
谜底」变成已确认事实，下游 Core Bible 与 Planning 会当成输入照抄。所以
`architecture_problems()` 对 `unknown` 带正文、`proposed` 缺正文都会报。

## local_key 是本次生成内的临时标识，不是 ID

模型只写 `local_key`（`spine_01`、`thread_rescue`），正式 ID 由应用层分配
（`story_id` 也是服务端填）。`local_key` 必须满足两条工程约束：

1. **唯一**：重号会让 `depends_on` / `related_threads` / `dependencies`
   指向两条线里的一条，而模型自己也不知道是哪一条。
2. **引用完整**：所有引用必须落在同一份文档里真实存在的 key 上。

两条都在 `architecture_problems()` 里查，重号在 `assign_local_keys()` 里
确定性修复（第二条加后缀），修不动的一律报出来而不是静默丢掉。

## character_ref 必须能落到 Bible 的人物上

设计文档把它列为第二个工程约束：`protagonist` / `friend` 只是临时语义引用，
不是人物实体。落不到 Bible（或 Opening Conditions）的人物上，人物架构就是
悬空的——下游没法把「叙事功能」绑到真实人物行上。所以校验时会给出可用 id
清单，而不是只说一句「无效」。
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

#: 开篇单元目标里出现这些词、且没有提到机制，就判定为「只做铺垫」。
_OPENING_BAN_WORDS = ("建立关系", "铺垫", "介绍世界观", "日常", "情谊建立")

#: 单个设计项的可信度。`unknown` 是正经取值：允许「这一项还没定」。
ArchitectureStatus = Literal["confirmed", "proposed", "unknown"]
#: 来源。`unknown` 项的 source 为 null。
ArchitectureSource = Literal["user_input", "derived", "ai_inferred"]
#: 文档生命周期。设计文档写作 `design_status`，取值与 Genesis 的
#: `lifecycle_status` 一一对应：proposed=draft / confirmed / superseded。
ArchitectureLifecycle = Literal["proposed", "confirmed", "superseded"]
#: 叙事线层级。main 可以有两条以上——双主线不是主次关系。
ThreadType = Literal["main", "secondary", "supporting"]
#: 线间交互方式。没有交互的多条线只是并排的两个故事。
InteractionType = Literal["cause", "conflict", "resource", "information", "character", "other"]
#: 结局边界。
#:
#: - `default` 是**当前倾向**，不是命令：它必须能被用户在导演台推翻
#:   （见 `ArchitectureBoundary.overridable_by_user`）。Contract 的
#:   `aut_user_owns_major_decisions` 说的是「终局走向由用户决定」，
#:   这里再写成 `required` 就是上游自相矛盾。
#: - `required` 只留给「用户已经明确拍板」的那一条结局。
#: - `undecided` 是正经取值：作者还没决定，不是缺陷。
BoundaryType = Literal["required", "default", "allowed", "prohibited", "undecided"]
#: 未决事项的优先级。
DecisionPriority = Literal["high", "medium", "low"]
#: 自评结论。
ValidationVerdict = Literal["pass", "warning", "fail"]


class ArchitectureItem(BaseModel):
    """一条带可信度的设计陈述。

    `content` 为 null 时 `status` 必须是 `unknown`——「不知道」和「空字符串」
    是两件事，前者是信息，后者是漏填。
    """

    content: str | None = None
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureCausalStep(BaseModel):
    """因果链上的一环。

    设计文档 §二.7 要求骨架体现因果而不是事件罗列：`causal_role` 说明这一环
    在因果上起什么作用，`depends_on` 说明它由哪些前序阶段推出来。
    """

    local_key: str = ""
    content: str | None = None
    causal_role: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureStorySpine(BaseModel):
    """故事整体的因果推进骨架。"""

    central_dramatic_question: ArchitectureItem = Field(default_factory=ArchitectureItem)
    core_causal_chain: list[ArchitectureCausalStep] = Field(default_factory=list)
    progression_logic: ArchitectureItem = Field(default_factory=ArchitectureItem)


class ArchitectureThread(BaseModel):
    """一条叙事线。

    `thread_type=main` 的线必须能独立推进（§二.6）：`completion_condition`
    为空说明这条线没有终点，写到一半就会悬着。
    """

    local_key: str = ""
    name: str = ""
    thread_type: ThreadType = "secondary"
    dramatic_goal: str | None = None
    driving_force: str | None = None
    progression_pattern: str | None = None
    completion_condition: str | None = None
    related_threads: list[str] = Field(default_factory=list)
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureThreadInteraction(BaseModel):
    """两条线之间的交互。`threads` 少于两个就不是交互。"""

    local_key: str = ""
    threads: list[str] = Field(default_factory=list)
    interaction_type: InteractionType = "other"
    description: str | None = None
    dramatic_effect: str | None = None
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureRevealLayer(BaseModel):
    """一个揭露层级。

    三个字段必须分开（§二.5）：读者知道的、人物知道的、客观真相。混成一句
    之后，写作时最容易出现「读者刚知道，人物就已经在用了」。
    `truth_revealed` 允许为 null——谜底还没定是正常状态。
    """

    layer: str = ""
    reader_revelation: str | None = None
    character_revelation: str | None = None
    truth_revealed: str | None = None
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureMystery(BaseModel):
    """一个谜题。

    `final_answer_required=True` 是承诺：全书必须回答它。所以这类谜题必须在
    `ending_requirements.required_resolutions` 里有对应条目，否则就是
    「埋了不填」——自检会报出来。
    """

    local_key: str = ""
    question: str | None = None
    known_facts: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(
        default_factory=list,
        description="前置依赖的谜题 local_key 列表（必须先解开该前置谜题才能解开本谜题，严禁填入叙事线ID）",
    )
    reveal_layers: list[ArchitectureRevealLayer] = Field(default_factory=list)
    final_answer_required: bool = False
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureInformationPolicy(BaseModel):
    """信息差策略：客观真相 / 人物认知 / 读者认知三者如何错开。"""

    description: str | None = None
    constraints: list[str] = Field(default_factory=list)
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureMysteryArchitecture(BaseModel):
    core_mystery: str | None = None
    mysteries: list[ArchitectureMystery] = Field(default_factory=list)
    information_policy: ArchitectureInformationPolicy = Field(
        default_factory=ArchitectureInformationPolicy
    )


class ArchitectureCharacter(BaseModel):
    """一个人物的叙事功能。

    `character_ref` 必须能映射到 Bible / Opening Conditions 的真实人物
    （设计文档的第二个工程约束）。`internal_conflict` 与
    `development_direction` 允许为空：那是 Core Bible 的活，这里只定方向。
    """

    character_ref: str = ""
    narrative_role: str | None = None
    dramatic_goal: str | None = None
    internal_conflict: str | None = None
    development_direction: str | None = None
    relationship_dynamics: list[str] = Field(default_factory=list)
    story_function: list[str] = Field(default_factory=list)
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureProgressionDimension(BaseModel):
    dimension: str = ""
    progression: str | None = None
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitecturePayoff(BaseModel):
    """一次需要兑现的回报。

    `required_setup` 是「兑现之前必须先发生什么」——没有铺垫的回报等于机械降神。
    """

    local_key: str = ""
    payoff: str | None = None
    required_setup: list[str] = Field(default_factory=list)
    emotional_effect: str | None = None
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureDramaticProgression(BaseModel):
    escalation_logic: str | None = None
    progression_dimensions: list[ArchitectureProgressionDimension] = Field(
        default_factory=list
    )
    payoff_strategy: list[ArchitecturePayoff] = Field(default_factory=list)
    repetition_control: str | None = None


class ArchitectureResolution(BaseModel):
    question: str | None = None
    resolution_requirement: str | None = None
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureBoundary(BaseModel):
    """结局边界。

    `prohibited` 是硬约束：它和 `payoff_strategy` 撞车时，说明设计在自相矛盾
    （一边禁止某个结局、一边承诺兑现它），自检会报出来。

    `default` 是「默认倾向」：导演台按它来推，但用户选择别的路时不报错。
    所以 `overridable_by_user` 必须为 true——一个不可推翻的 `default`
    其实就是 `required` 换了个名字。只有 `required` 允许是 false。
    """

    description: str | None = None
    boundary_type: BoundaryType = "undecided"
    #: 用户能否在交互里走另一条路。`default` 必须为 True。
    overridable_by_user: bool = True
    status: ArchitectureStatus = "proposed"
    source: ArchitectureSource | None = None


class ArchitectureEndingRequirements(BaseModel):
    required_resolutions: list[ArchitectureResolution] = Field(default_factory=list)
    outcome_boundaries: list[ArchitectureBoundary] = Field(default_factory=list)
    ending_direction: ArchitectureItem = Field(default_factory=ArchitectureItem)


class ArchitectureUnresolvedDecision(BaseModel):
    """仍需作者决定的问题。

    这不是失败清单，而是「进入 Core Bible 之前必须先问作者什么」。没有这一块，
    下一阶段会把 AI 的候选当成既定事实继续往下盖。
    """

    question: str = ""
    impact: str = ""
    decision_priority: DecisionPriority = "medium"


class ArchitectureValidation(BaseModel):
    """模型自评。自评不是证据，但它必须自洽：说 warning 就要列 issue。"""

    contract_compliance: ValidationVerdict = "warning"
    causal_coherence: ValidationVerdict = "warning"
    thread_coherence: ValidationVerdict = "warning"
    mystery_coherence: ValidationVerdict = "warning"
    missing_dependencies: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class ArchitectureMetadata(BaseModel):
    """追踪信息。整块由服务端填写，模型输出里的这一块会被丢弃。

    `story_id` 不能由模型生成（它会写 `story_001` 这类示例值）；
    `confirmed_at` 是审计要回答的「什么时候定下来的」，不在设计文档的
    Schema 里，属于工程扩展。
    """

    story_id: str = ""
    source_versions: dict[str, str] = Field(default_factory=dict)
    confirmed_at: str | None = None
    #: 作者把已确认架构退回草案时留下的一次审计痕迹。没有「修订版本」之前，
    #: 这是唯一能回答「这份设计什么时候被动过」的地方。
    previous_confirmed_at: str | None = None
    reopened_at: str | None = None


# ==================== Architecture v2.1 增量模型 ====================

class CharacterArcStage(BaseModel):
    stage_id: str
    stage_name: str
    trigger_event: str
    behavioral_and_emotional_shift: str


class CharacterArcPlan(BaseModel):
    character_id: str
    narrative_role: str
    starting_flaw_or_baseline: str = ""
    arc_stages: list[CharacterArcStage] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_flaw(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("starting_flaw_or_baseline"):
                data["starting_flaw_or_baseline"] = (
                    data.get("starting_flaw")
                    or data.get("flaw")
                    or data.get("baseline")
                    or "具备特定性格惯性与初始缺陷"
                )
        return data


class StoryArcBlueprint(BaseModel):
    """一段「幕」——只写局面，不写剧本。

    刻意**没有** `estimated_chapter_range`：幕是「满足退出条件就结束」，不是
    「第 1–3 章」。写成章号会让远期幕伪装成已确定的规划，逼下游把用户往
    预设节点上赶。

    只有 `current=True` 的那一幕会作为导演台的叙事引力；其余是**升级层级**
    （Escalation Tier）：只写「如果故事走到那里，压力会变成什么样」，不写
    具体事件、不写章数预算，等前一幕的退出条件满足后由规划抬上来。
    """

    arc_id: str
    arc_name: str
    #: 升级层级里的大致先后。服务端据此派生 `current`，模型不自己标。
    order_hint: int = Field(default=1, ge=1)
    #: 是否当前幕。规范化时按 `order_hint` 最小者派生，作者可在面板里改。
    current: bool = False
    #: 这一幕要打赢的局部战役目标（战略层，不是情节清单）。
    arc_goal: str
    central_tension: str
    #: 眼下能用的客观条件：在场的人、可用的词/物件、还没关上的缝隙。
    #: 写「有什么可利用」，「怎么利用」留给用户在导演台决定。
    #: 升级层级不写这一项——那些条件那时候才知道。
    entry_leverage: list[str] = Field(default_factory=list)
    #: 幕的退出条件（状态级，不是章号）：满足任意一条，这一幕就算走完。
    exit_conditions: list[str] = Field(default_factory=list)
    #: 这一幕推进的主要叙事线（引用 narrative_threads.thread_id）。
    target_threads: list[str] = Field(default_factory=list)
    target_character_arc_stages: list[str] = Field(default_factory=list)
    tone_and_relief_beat: str = ""
    #: 幕结束时世界 / 关系 / 认知必须发生的不可逆位移（人读用）。
    exit_state_shift: str = ""
    #: 软时长：只对当前幕有意义。达到 max 时规划强制结算本幕出过渡章；
    #: 升级层级留空，否则「各幕章数相加」又会变成全书章节预算。
    soft_span: dict[str, int] = Field(default_factory=dict)
    #: 运行时指针：这一档什么时候被抬上来 / 什么时候走完（章号，事后事实）。
    #: 由 `volume_state` 在每章定稿后写入，模型不写。`resolved_at_chapter`
    #: 不为空 = 这一幕已经走完，不会再被抬上来。
    started_at_chapter: int | None = None
    resolved_at_chapter: int | None = None
    #: 判定这一幕走完的依据（终稿对账给的那句话），供作者回看。
    exit_evidence: str = ""


class WorldClockStep(BaseModel):
    clock_step: int = Field(ge=1)
    pressure_source: str
    escalation_effect: str


class ForeshadowBlueprint(BaseModel):
    """伏笔账本的一条。

    刻意**没有** `target_plant_arc_id` / `target_close_stage`：那是在开局就替用户
    决定「第几幕埋、第几幕收」。真实推进里用户可能第 3 章就撞上本该第 15 章
    才出现的东西，整张时间表会全部错位。这里只登记「欠读者一件事」和它可能
    关联到什么，何时兑现由导演台在推进时按到期程度抓取。
    """

    foreshadow_id: str
    summary: str
    linked_target_id: str = ""
    importance: int = Field(default=3, ge=1, le=5)
    #: 账本状态。开局只允许 planted / dormant；paid_off 由运行时写入。
    status: Literal["planted", "dormant", "paid_off"] = "dormant"
    #: 这一笔可能指向哪类秘密（mystery_id、势力 id 或一句分类描述）。
    potential_targets: list[str] = Field(default_factory=list)


class MysteryRevealLayerV2(BaseModel):
    layer: str
    reader_revelation: str = ""
    character_revelation: str = ""


class MysteryBlueprintV2(BaseModel):
    """开局可见的谜题。

    这里**不重写**三层揭示剧本：Bible 的 `mystery_registry.reveal_plan` 已经是
    那一层的主人，架构再写一遍只会两处打架。架构只负责回答「读者现在在想
    什么」「它能不能先于哪个谜题解开」，以及开局能看见的异常表现。
    """

    mystery_id: str
    question: str
    dependencies: list[str] = Field(
        default_factory=list,
        description="前置依赖的谜题 local_key 列表（必须先解开该前置谜题才能解开本谜题，严禁填入叙事线ID）",
    )
    #: 开局就能观察到的异常表现——伏笔挂靠点。不写谜底。
    initial_anomaly: str = ""
    #: true = 承诺全书必须回答；这类谜题要在 required_resolutions 里有对应条目。
    final_answer_required: bool = False


class MysteryAndForeshadowBlueprint(BaseModel):
    core_mystery: Optional[str] = None
    mysteries: list[MysteryBlueprintV2] = Field(default_factory=list)
    foreshadow_blueprints: list[ForeshadowBlueprint] = Field(default_factory=list)
    information_policy: str = ""


class NarrativeArchitectureV2_1(BaseModel):
    architecture_version: Literal["2.1"] = "2.1"
    design_status: ArchitectureLifecycle = "proposed"
    story_spine: dict[str, Any] = Field(default_factory=dict)
    narrative_threads: list[dict[str, Any]] = Field(default_factory=list)
    thread_interactions: list[dict[str, Any]] = Field(default_factory=list)
    character_arcs: list[CharacterArcPlan] = Field(default_factory=list)
    story_arcs: list[StoryArcBlueprint] = Field(default_factory=list)
    world_escalation_clock: list[WorldClockStep] = Field(default_factory=list)
    mystery_and_foreshadow_blueprint: MysteryAndForeshadowBlueprint = Field(
        default_factory=MysteryAndForeshadowBlueprint
    )
    ending_requirements: dict[str, Any] = Field(default_factory=dict)
    unresolved_decisions: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_cross_references(self):
        all_stage_ids = {
            s.stage_id
            for ca in self.character_arcs
            for s in ca.arc_stages
            if s.stage_id
        }
        for arc in self.story_arcs:
            for s_id in arc.target_character_arc_stages:
                if s_id and all_stage_ids and s_id not in all_stage_ids:
                    raise ValueError(f"StoryArc {arc.arc_id} 的 target_character_arc_stages 包含未定义的 stage_id: {s_id}")
        # 当前幕必须唯一：导演台按它取叙事引力，两条同时声称「我是当前幕」
        # 时没人知道该听谁的。一条都没有时退回 order_hint 最小者（见
        # `story_arcs.normalize_arcs`），所以这里只拦「多于一条」。
        current = [arc for arc in self.story_arcs if arc.current]
        if len(current) > 1:
            raise ValueError(
                "story_arcs 里同时有 "
                f"{len(current)} 条 current=true（{', '.join(a.arc_id for a in current)}）："
                "当前幕只能有一个。"
            )
        return self

    @model_validator(mode="after")
    def validate_opening_arc(self):
        """开篇幕硬约束（v4.0）。

        日志证据：arc_01 曾被规划成 1-5 章「废墟同行·情谊建立」，于是全书唯一的卖点
        （时间回溯）要等第 11 章才出现，黄金三章全是铺垫。章数上下限改由
        `soft_span` 表达后，这里只钉「第一幕不许只做铺垫」与规模上限。
        """
        if not self.story_arcs:
            return self
        first = self.story_arcs[0]
        goal = first.arc_goal or ""
        if any(w in goal for w in _OPENING_BAN_WORDS) and "机制" not in goal:
            raise ValueError(f"第一幕的目标不得只做铺垫：{goal!r}")
        if len(self.story_arcs) > 12:
            # 这里只拦病态数量；「1 条当前幕 + 至多 4 条升级层级」的设计上限由
            # `architecture_problems()` 报出来，不阻断生成——否则一份可读的草案
            # 会因为多写了两条远期方向直接变成 422。
            raise ValueError(f"arc 数 {len(self.story_arcs)} 超过上限 12")
        return self


class ArchitectureDocument(BaseModel):
    """整份叙事架构。

    顶层字段与设计文档 §5 的 JSON Schema 一致，只多一个 `metadata`
    （服务端追踪用，理由见 `ArchitectureMetadata`），并包含 v2.1 扩展。
    """

    schema_version: str = "2.1"
    stage: Literal["narrative_architecture"] = "narrative_architecture"
    design_status: ArchitectureLifecycle = "proposed"
    metadata: ArchitectureMetadata = Field(default_factory=ArchitectureMetadata)
    story_spine: ArchitectureStorySpine = Field(default_factory=ArchitectureStorySpine)
    narrative_threads: list[ArchitectureThread] = Field(default_factory=list)
    thread_interactions: list[ArchitectureThreadInteraction] = Field(default_factory=list)
    mystery_architecture: ArchitectureMysteryArchitecture = Field(
        default_factory=ArchitectureMysteryArchitecture
    )
    character_architecture: list[ArchitectureCharacter] = Field(default_factory=list)
    dramatic_progression: ArchitectureDramaticProgression = Field(
        default_factory=ArchitectureDramaticProgression
    )
    ending_requirements: ArchitectureEndingRequirements = Field(
        default_factory=ArchitectureEndingRequirements
    )
    unresolved_decisions: list[ArchitectureUnresolvedDecision] = Field(
        default_factory=list
    )
    architecture_validation: ArchitectureValidation = Field(
        default_factory=ArchitectureValidation
    )
    # v2.1 扩展字段
    character_arcs: list[CharacterArcPlan] = Field(default_factory=list)
    story_arcs: list[StoryArcBlueprint] = Field(default_factory=list)
    world_escalation_clock: list[WorldClockStep] = Field(default_factory=list)
    mystery_and_foreshadow_blueprint: Optional[MysteryAndForeshadowBlueprint] = None


class ArchitectureProblem(BaseModel):
    """确定性自检发现的问题。不阻断，但作者必须看见。"""

    field: str = ""
    issue: str = ""


class ArchitectureGenerateResponse(BaseModel):
    """`POST /architecture/generate` 的返回体。

    `source=fallback` 表示模型没给出可用结果（或 provider=fake），此时文档
    只剩骨架——前端必须能区分「没生成」与「生成了一份空架构」。
    """

    document: ArchitectureDocument
    source: Literal["model", "fallback"] = "model"
    problems: list[ArchitectureProblem] = Field(default_factory=list)


class ArchitectureView(BaseModel):
    """`GET /architecture` 的返回体：已落库的那一份。"""

    document: ArchitectureDocument | None = None
    confirmed: bool = False
    design_status: str = "proposed"
    #: 主线 / 支线条数，方便一眼看出「有没有真正的双主线」。
    main_threads: int = 0
    thread_count: int = 0
    mystery_count: int = 0
    #: 还需作者决定的问题数。
    open_decisions: int = 0
    #: 自检结论（GET 也会重跑，不只是生成时）。
    problems: list[ArchitectureProblem] = Field(default_factory=list)
    #: 已确认架构能否退回草案重新生成。建书后为 false——
    #: 章节已经照着这份设计写了，覆盖它等于让细纲指向一份不存在的设计。
    can_reopen: bool = False
    #: `can_reopen=false` 的原因，直接展示给作者，别让他对着灰按钮猜。
    locked_reason: str | None = None


def document_summary(document: ArchitectureDocument) -> dict[str, Any]:
    """给日志/断言用的小结，不含正文。"""
    return {
        "design_status": document.design_status,
        "threads": [item.local_key for item in document.narrative_threads],
        "main_threads": [
            item.local_key
            for item in document.narrative_threads
            if item.thread_type == "main"
        ],
        "mysteries": [item.local_key for item in document.mystery_architecture.mysteries],
        "characters": [item.character_ref for item in document.character_architecture],
        "open_decisions": len(document.unresolved_decisions),
        "verdicts": document.architecture_validation.model_dump(
            include={"contract_compliance", "causal_coherence", "thread_coherence",
                     "mystery_coherence"}
        ),
    }
