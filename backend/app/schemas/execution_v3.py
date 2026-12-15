"""执行层新范式数据结构定义 (Execution Tier v3.0)。

包含：
1. Director v3.0 回合级场景导演台 (StateDeltas, DramaticIntent, DirectorOptionV3)
2. Actor v2.0 按需微试演
3. Narrator v3.0 场景执笔与防复读规格
4. Reviewer v2.0 & ChapterEditor 质量闸门质检与定向精修
"""

from __future__ import annotations

import logging
import re

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.style_quality import StyleEditorView

logger = logging.getLogger("noveldirector.execution_v3")


# ===========================================================================
# 1. Director v3.0: 强类型 StateDeltas 与场景导演选项
# ===========================================================================

StrategyType = Literal[
    "advance_main",
    "humor_relief",
    "conflict_escalation",
    "reversal",
    "foreshadow",
    "character_arc",
]

InventoryAction = Literal["gain", "lose", "use", "transfer"]
ForeshadowAction = Literal["plant", "reinforce", "reveal", "close"]
PersistenceType = Literal["standard", "persistent_across_resets"]


class CharacterUpdateV3(BaseModel):
    """单个角色状态变更"""
    character_id: str
    status: Optional[str] = None  # alive | dead | missing | unknown | None
    emotional_state: Optional[str] = None
    location_name: Optional[str] = None
    #: 体感/身体状况（"左臂划伤"、"体力见底"）。
    #:
    #: 结算期只给 `condition_changes`（一句话列表），映射到这里才落得进
    #: `CharacterRuntimeState.physical_condition`。缺这个字段时那一整段映射
    #: 是死代码——模型写了"中了一刀"，状态里一个字都没变。
    physical_condition: Optional[str] = None
    stat_changes: dict[str, Any] = Field(default_factory=dict)


class RelationshipUpdateV3(BaseModel):
    """角色双向/单向关系变更"""
    character_ids: list[str] = Field(min_length=2, max_length=2)
    affinity_delta: int = Field(default=0, ge=-30, le=30)
    trust_delta: int = Field(default=0, ge=-30, le=30)
    new_dynamic: Optional[str] = None


#: 结算期的道具动作。`pledge`（抵押/押上）不是库存流转，它把一个道具变成
#: 某种承诺的凭据；旧版只有 gain/lose/use/transfer，模型只能把"押上"硬塞进 use。
SettlementInventoryAction = Literal["gain", "lose", "use", "pledge", "transfer"]


class InventoryOpV3(BaseModel):
    """道具流转操作"""
    action: InventoryAction | SettlementInventoryAction = "gain"
    owner_character_id: str = ""
    item_name: str = ""
    persistence: PersistenceType = "standard"


class CharacterUpdateSettlementV3(BaseModel):
    """结算期角色更新：只写状态与体感变化，**不写好感/信任数值**。"""

    character_id: str = ""
    status: Optional[str] = None
    emotional_state: Optional[str] = None
    location_name: Optional[str] = None
    condition_changes: list[str] = Field(default_factory=list)


class RelationshipUpdateSettlementV3(BaseModel):
    """关系变化：只写变成什么关系，不写 delta 数字。"""

    character_ids: list[str] = Field(default_factory=list)
    new_dynamic: Optional[str] = None


class ThreadProgressSettlementV3(BaseModel):
    """剧情线推进：只写方向与一句进展，不写 0.34 这种伪精确数值。"""

    thread_id: str = ""
    update: str = ""


class KnowledgeGainV3(BaseModel):
    """角色获悉事实操作"""
    character_id: str
    fact_key: str  # 英文短标识
    fact: str      # 本回合新获悉的事实
    persistence: PersistenceType = "standard"


class ThreadProgressUpdateV3(BaseModel):
    """剧情线推进。

    结算期只写**这一拍让这条线走到了哪**（`update` 一句话），不写百分比——
    章中的"进度 0.34"是编出来的，作者也没法验证。`new_progress` 保留给旧响应
    与需要精确对账的场合；为 None 时状态层只记账、不动那个小数。
    """

    thread_id: str
    new_progress: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    update: str = ""


class ForeshadowOpV3(BaseModel):
    """伏笔操作"""
    foreshadow_id: str
    action: ForeshadowAction
    note: str = ""


class StateDeltasV3(BaseModel):
    """强类型状态增量，替换脆弱的 to_value 万能字典"""
    character_updates: list[CharacterUpdateV3] = Field(default_factory=list)
    relationship_updates: list[RelationshipUpdateV3] = Field(default_factory=list)
    inventory_ops: list[InventoryOpV3] = Field(default_factory=list)
    knowledge_gains: list[KnowledgeGainV3] = Field(default_factory=list)
    thread_progress_updates: list[ThreadProgressUpdateV3] = Field(default_factory=list)
    foreshadow_ops: list[ForeshadowOpV3] = Field(default_factory=list)
    #: 已废弃：旧版用于对齐 waypoints 的打分依据。锚点现在只认
    #: `DivergenceV3.fulfillments`；这里保留是为了让旧请求与旧快照仍能解析。
    fulfills_waypoint_ids: list[str] = Field(default_factory=list)
    unlocks_guard_ids: list[str] = Field(default_factory=list)
    #: 一句话 Canon 事实。允许为空：宁可不记这条时间线事件，也不要写一句
    #: "本回合发生了一次状态位移"这种谁都能填的占位话污染正典。
    timeline_event_summary: str = Field(
        default="", description="一句话客观记录本回合结束时已发生的 Canon 事实"
    )


class DirectorNotesV3(BaseModel):
    """给写手看的导演备注：**选前不给作者看**，防止剧透。

    旧版这里挂着 dramatic_goal / emotional_shift / dialogue_subtext，
    一个选项就要写三段戏剧分析；而作者只看得到标题与动作。拆出来之后，
    选前的选项只保留「作者需要知道的」两件事。
    """

    information_gap: str = Field(default="", description="本场人物之间的认知差")
    tone_hint: str = Field(default="", description="这一场的语气与节奏方向")


class DirectorOptionV3(BaseModel):
    """选前的**轻意图**：作者挑路，不替它推演结果。

    旧版一个选项里同时有 turn_beat_outline（3~4 句完整动作）+ risk_or_cost +
    opposition + cost_paid + divergence + dramatic_intent + state_deltas + scores。
    「付出代价」同一件事在四个字段里各写一遍；三个选项各全量推演一遍状态，
    作者只选一个，另外两份直接作废；自由输入时三份全废。

    现在选前只回答两件事：**打算干什么**（不写结果）与**机会和风险是什么**。
    真正落地成 beat、代价与状态增量，都在选定之后对那一条路单独推演
    （`TurnResolutionV3`）。
    """

    option_id: str = Field(description="A | B | C 或自定义标识")
    strategy_type: StrategyType = "advance_main"
    title: str = Field(min_length=4, max_length=60, description="8~16字，明确指出这条路的走法")
    scene_location: str = Field(description="这一拍发生在哪里")
    action_intent: str = Field(
        default="",
        description="打算干什么：一句话说清这条路的第一步动作，**不写结果**",
    )
    stakes_and_risk: str = Field(
        default="",
        description="机会与风险：成了能换到什么、不免要付出或背上什么",
    )
    director_notes: DirectorNotesV3 | None = Field(default=None)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_option(cls, data: Any) -> Any:
        """旧快照/旧响应：把重字段降级成轻意图，不丢作者已经选过的那条路。

        旧选项的正文骨架在 `turn_beat_outline`，风险在 `risk_or_cost`，
        认知差在 `dramatic_intent`。这里只搬这三样；`state_deltas` 之类在结算
        时才需要，选中后由 `resolve_turn` 重新推演。
        """
        # 已经构造好的选项（比如视界把 `DirectorOptionV3` 实例交给子类
        # `DirectorOptionView`）先摊平成 dict。
        #
        # pydantic 只在输入是**同一个类**的实例时直接放行；父类实例交给子类
        # 校验会被判成 `model_type` 错误——而视界正是这么传的，于是整页 500。
        if isinstance(data, BaseModel):
            data = data.model_dump()
        if not isinstance(data, dict):
            return data
        data = dict(data)

        if not data.get("action_intent"):
            outline = data.get("turn_beat_outline") or []
            if isinstance(outline, str):
                outline = [outline]
            first = next((str(b).strip() for b in outline if str(b).strip()), "")
            if first:
                data["action_intent"] = first
        if not data.get("stakes_and_risk"):
            div = data.get("divergence") if isinstance(data.get("divergence"), dict) else {}
            data["stakes_and_risk"] = str(
                data.get("risk_or_cost") or div.get("immediate_cost") or ""
            )
        if data.get("director_notes") is None:
            intent = data.get("dramatic_intent")
            if isinstance(intent, dict):
                data["director_notes"] = {
                    "information_gap": intent.get("information_gap") or "",
                    "tone_hint": intent.get("emotional_shift") or intent.get("dialogue_subtext") or "",
                }
        return data

    @property
    def turn_beat_outline(self) -> list[str]:
        """旧字段的投影：只剩一句「打算干什么」。

        只为让仍在读旧字段的调用方（节点账本、节奏器）不至于 500；
        它们拿到的也只是意图，不是三段已排好的戏。
        """
        return [self.action_intent] if self.action_intent else []

    @property
    def dramatic_intent(self) -> dict[str, Any]:
        """旧字段的投影：只剩认知差与语气。"""
        notes = self.director_notes
        return {
            "information_gap": notes.information_gap if notes else "",
            "tone_hint": notes.tone_hint if notes else "",
        }

    @property
    def risk_or_cost(self) -> str:
        return self.stakes_and_risk


class DirectorOptionView(DirectorOptionV3):
    """发给浏览器的选项：**去掉 `director_notes`**。

    备注是写给写手的（认知差、语气方向），说了就等于把这一拍的底牌摊给作者。
    前端不渲染只是"看不见"，字段还在 JSON 里；这里直接不出现在响应中。
    旧快照的兼容投影由父类 `_coerce_legacy_option` 负责，所以仍然继承。
    """

    director_notes: DirectorNotesV3 | None = Field(default=None, exclude=True)


class DirectorOptionsOutputV3(BaseModel):
    """Director v3.0 选前输出契约：3 条轻意图。"""

    options: list[DirectorOptionV3] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def validate_options_distinct(self) -> "DirectorOptionsOutputV3":
        if len(self.options) < 2:
            return self

        seen_titles = set()
        seen_intents = set()
        for opt in self.options:
            norm_title = opt.title.strip()
            if norm_title in seen_titles:
                raise ValueError(f"场景导演选项标题重复: '{norm_title}'，各选项必须提供差异化的剧情切入点")
            seen_titles.add(norm_title)

            intent = opt.action_intent.strip()
            if intent and intent in seen_intents:
                raise ValueError(
                    f"选项 {opt.option_id} 的 action_intent 与其它选项雷同复制，违背同题异构原则"
                )
            seen_intents.add(intent)
        return self

    def __iter__(self):
        return iter(self.options)

    def __len__(self):
        return len(self.options)

    def __getitem__(self, idx):
        return self.options[idx]


class CostPaidV3(BaseModel):
    """结算时定下的代价：一句话写清付出了什么。"""

    cost_id: str = ""
    summary: str = Field(default="", description="这一拍让主角付出了什么，一句话说清")
    irreversible: bool = False


class DraftDeltasV3(BaseModel):
    """选定之后**单线**推演的状态增量。

    只推作者选中的这一条路。旧版在选前把 A/B/C 三条全推一遍，两条直接作废；
    自由输入时三份全废。这里还去掉了三类无依据的数值：
    `affinity_delta` / `trust_delta`（对一具尸体加信任度就是这么来的）、
    `new_progress` 小数（0.34 对叙事毫无意义）、`fulfills_waypoint_ids`（路标已删）。
    """

    character_updates: list[CharacterUpdateSettlementV3] = Field(default_factory=list)
    relationship_updates: list[RelationshipUpdateSettlementV3] = Field(default_factory=list)
    inventory_ops: list[InventoryOpV3] = Field(default_factory=list)
    knowledge_gains: list[KnowledgeGainV3] = Field(default_factory=list)
    thread_progress_updates: list[ThreadProgressSettlementV3] = Field(default_factory=list)
    foreshadow_ops: list[ForeshadowOpV3] = Field(default_factory=list)
    unlocks_guard_ids: list[str] = Field(default_factory=list)
    cost_paid: CostPaidV3 | None = None
    timeline_event_summary: str = Field(default="", description="一句话客观记录本回合结束时的 Canon 事实")
    #: 这一拍踩中了本章局面要素里的哪几个（可以一个都没有）
    fulfills_affordance_ids: list[str] = Field(default_factory=list)


class SceneBeat(BaseModel):
    """一个 beat = 一次读者能看见的状态位移。

    beat 由**结算**（`TurnResolutionV3`）产出，是这一拍唯一的叙事事实来源：
    互动片段与最终正文都是它的两次渲染。选前的选项不含 beat，摘要节点也不许
    新增 beat——否则作者在互动层看到的手册、听到的台词，可能根本不在成稿里。
    """

    beat_no: int = 0
    action: str = Field(default="", description="谁做了什么、付出或得到了什么")
    #: 关键台词。**必须是人物会当真说出口的话**，用引号括起来；没有台词就留空。
    #:
    #: 旧版描述是"关键台词或潜台词"，于是模型填的是描述：日志里 15 个 beat 的
    #: dialogue 字段全是一句话概括（"他记得那里有人叫他吃"、"（条文官：规则必须
    #: 执行）"），没有一句带引号——整章对白占比 5%。字段契约不写清楚，下游就只能
    #: 拿到摘要。潜台词改由 `subtext` 承载，两者不再共用一格。
    dialogue: str = Field(
        default="",
        description='人物会说出口的关键台词，必须用引号，例如：“别碰那个。”没有就留空',
    )
    #: 潜台词：这句台词底下真正在说的是什么。不给读者，给 Narrator 定语气。
    subtext: str = Field(default="", description="对白底下真正在表达的东西，没有就留空")
    prop: str = Field(default="", description="本 beat 涉及的道具/线索，用于跨 beat 连续性校验")
    #: 叙事重要性 1~3，决定整章渲染时这个 beat 分到多少字。
    weight: int = Field(default=1, ge=1, le=3)

    def __init__(self, **data: Any) -> None:
        super().__init__(**data)

    @model_validator(mode="after")
    def _strip_second_person(self) -> "SceneBeat":
        # 互动层用第二人称「你」，成稿跟随 `pov_mode`。beat 是两者的公共上游，
        # 必须 POV 中性：写进 beat 的「你」会被渲染器原样带进第三人称正文。
        self.action = _neutralize_pov(self.action)
        self.dialogue = _neutralize_pov(self.dialogue)
        return self

    @field_validator("dialogue")
    @classmethod
    def _dialogue_must_be_quoted(cls, value: str) -> str:
        """台词字段里没有引号，就当没过填。

        "（条文官：规则必须执行）" 这种写法在提示词里会被渲染器当成舞台指示，
        正文里一个字都不会多出对白。与其让下游猜，不如在入口处就把这格清掉，
        让渲染器知道"这一拍没有说话"。
        """
        text = (value or "").strip()
        if not text:
            return ""
        if any(mark in text for mark in ("“", "”", "\"", "「", "」", "‘", "’")):
            return text
        logger.warning("beat 的 dialogue 没有引号，已视为空台词: %r", text[:40])
        return ""


#: beat 里不许出现的第二人称主语。「你」只能活在互动片段里：成稿按用户设定的
#: POV（默认第三人称有限）渲染，把互动层的「你」带进去就是视角穿帮。
_POV_SECOND_PERSON = re.compile(r"你(?!们)")


def _neutralize_pov(text: str) -> str:
    """把 beat 里的第二人称降级成中性主语。

    不做"你 → 他/她"的猜测：beat 里本来就不该有主语不明的人称，模型写了
    「你推开门」，说明它把互动层的人称带进了结构层。这里只把它换成「主角」，
    让渲染器按 `pov_mode` 重新指派视角，而不是在结构层先钉死一个人。
    """
    if not text or not _POV_SECOND_PERSON.search(text):
        return text
    return _POV_SECOND_PERSON.sub("主角", text)


class TurnResolutionV3(BaseModel):
    """选后结算：这一条路**真的**怎么走完、留下了什么。

    `scene_beats` 是结构化 beat，不再是几句自由文本：互动片段与最终正文
    都从它渲染，作者在互动层看到的动作、台词、道具，成稿里必然有对应。
    """

    outcome: Literal["full_success", "partial_success", "failure", "escalation"] = "partial_success"
    scene_beats: list[SceneBeat] = Field(
        default_factory=list,
        max_length=5,
        description="2~4 个按顺序展开的 beat：谁做了什么 → 世界怎么回。不写结果总结",
    )
    #: 这一拍结束时人和物停在哪。互动层与整章渲染都靠它接缝。
    end_state: str = Field(default="", description="谁在哪、手上还有什么、还剩多久")
    draft_deltas: DraftDeltasV3 = Field(default_factory=DraftDeltasV3)


# ===========================================================================
# 3. Narrator v3.0: 场景执笔与防复读
# ===========================================================================

class TurnRenderResponse(BaseModel):
    chapter_no: int
    turn_no: int
    prose: str
    word_count: int
    timeline_event_summary: str
    banned_repetitions_added: list[str] = Field(default_factory=list)


class SceneStyleDirectives(BaseModel):
    """场景级风格指令（Director 管辖）。

    四层风格里的最内层：只作用于**当前场景**，不允许修改项目级
    StyleAndToneGuard，也不允许改变 beat 里的事件。没有特殊要求时保持全空，
    Style Context Builder 会整块跳过——空对象不该在提示词里占位置。
    """

    narrative_focus: list[str] = Field(default_factory=list)   # 本场要突出的东西
    dialogue_emphasis: str = ""                                # 对白的局部要求
    description_emphasis: str = ""                             # 描写的局部要求
    emotional_intensity: Literal["low", "medium", "high", ""] = ""
    humor_level: Literal["low", "medium", "high", ""] = ""

    def is_empty(self) -> bool:
        return not (
            self.narrative_focus
            or self.dialogue_emphasis
            or self.description_emphasis
            or self.emotional_intensity
            or self.humor_level
        )


class TurnSceneSummary(BaseModel):
    """一回合的互动片段（`summary`）+ 从结算抄来的一份 beat 清单。

    两层职责必须分清：

    * **互动层**（`summary`）：第二人称「你」的沉浸式短片段，150~250 字，只给
      作者当下"看见世界怎么回应"。它是参考稿，不进最终正文，也不参与字数判据。
    * **结构层**（`beats` / `end_state`）：全部来自选后结算，是这一拍唯一的叙事
      事实。整章成稿按 `pov_mode` 从这里重写。

    为什么两层的 beat 是同一份：如果互动片段由模型自由发挥、成稿另起一套 beat，
    作者在互动层看到的手册、听到的台词就可能不在成稿里。这里只做**复制**，不做
    再生成——摘要节点只负责"演成短片段"，不许新增事实。
    """

    turn_no: int
    summary: str = Field(
        default="",
        description="150~250 字第二人称互动片段：一句对白、一个具体动作，收在提问或半拍上",
    )
    #: 从 `TurnResolutionV3.scene_beats` 原样抄来的结构层。摘要节点不得改写。
    beats: list[SceneBeat] = Field(default_factory=list)
    end_state: str = Field(default="", description="从结算抄来：谁在哪、还剩什么、剩多久")
    #: 场景级风格指令。没有特殊要求时留空对象。
    scene_style_directives: SceneStyleDirectives = Field(default_factory=SceneStyleDirectives)


# ===========================================================================
# 4. Reviewer v2.0 & ChapterEditor: 全章质检与定向精修
# ===========================================================================

class ReviewerScoresV2(BaseModel):
    """各维度 0~10 整数打分，7分为商业及格线"""
    hook_and_cliffhanger: int = Field(ge=0, le=10)
    tone_and_emotion_fit: int = Field(ge=0, le=10)
    pacing_and_anti_water: int = Field(ge=0, le=10)
    payoff_and_tension: int = Field(ge=0, le=10)
    character_voice_and_ooc: int = Field(ge=0, le=10)
    pov_consistency: int = Field(ge=0, le=10)


class CheckItem(BaseModel):
    """一条二值检查项。

    为什么不打分：日志里 Reviewer 给了 6→7 的"进步"，而正文一个字没变。
    0~10 的分数是可漂移的，`passed: bool` 加上可验证的原文证据才不可辩驳。
    """

    check_id: str
    question: str = ""
    passed: bool
    evidence: str = Field(default="", description="passed=false 必填，必须是正文原文片段")
    fix: str = Field(default="", description="passed=false 必填，可执行的修改指令")


class ChapterReviewOutputV3(BaseModel):
    """Reviewer v3.0：二值清单 + 失败路由。

    `verdict` 由 `services/quality/gate.decide()` 在代码层判定，不交给模型——
    模型只负责回答 9 个"是/否"并给出证据。
    """

    verdict: Literal["PASS", "REWRITE", "REJECT"] = "REJECT"
    checks: list[CheckItem] = Field(default_factory=list)
    rewrite_brief: dict[str, Any] = Field(
        default_factory=dict,
        description='{"must_add": [...], "must_cut": [...], "must_change": [...]}',
    )
    #: 仅作趋势参考，不参与判定
    scores: Optional[ReviewerScoresV2] = None
    #: 代码层算出来的路由（blueprint / director / editor），供前端展示
    route: str = ""
    #: 兼容旧调用方（含前端）。**必须是真实字段**：写成 @property 时
    #: `model_dump()` 不会序列化它，前端拿到的永远是 undefined（§19.3 收尾时发现）。
    overall_pass: bool = False

    @model_validator(mode="after")
    def _sync_overall_pass(self) -> "ChapterReviewOutputV3":
        object.__setattr__(self, "overall_pass", self.verdict == "PASS")
        return self

    @property
    def failed_ids(self) -> set[str]:
        return {c.check_id for c in self.checks if not c.passed}


class ChapterReviewOutputV2(BaseModel):
    """Reviewer v2.0 输出结构"""
    overall_pass: bool = Field(description="所有单项 >= 7 且 contract_violations 为空时才为 true")
    scores: ReviewerScoresV2
    contract_violations: list[str] = Field(
        default_factory=list,
        description="违背时间线、剧透禁区、出现内部代号或遗漏路标的问题，无则 []",
    )
    repeated_cliches_detected: list[str] = Field(
        default_factory=list,
        description="文中出现次数过多导致审美疲劳的词句，如'惊疑x6'",
    )
    actionable_fix_instructions: list[str] = Field(
        default_factory=list,
        description="给修稿编辑的明确、可执行修改指令；若 overall_pass 为 true 则 []",
    )


class ChapterEditorResult(BaseModel):
    """ChapterEditor 定向精修结果"""
    original_text: str
    edited_text: str
    fixes_applied: list[str] = Field(default_factory=list)
    word_count: int
    attempt: int = 1


class ChapterRefineResult(BaseModel):
    """作者手动点「AI 一键精修」的一次结果。

    与 `ChapterEditorResult` 的区别：那个是**闸门自动闭环**里的中间产物
    （只对 editor 级病灶生效，且不保证复检过）；这个是作者显式发起的一次
    全文精修 + 复检，必须如实报告"改没改、过没过、还差哪几条"。

    精修后的正文本身不在这里重复存一份——它就在 `full_prose` 里。同一段
    3000 字正文在响应里出现两次，只会让前端拿到两个可能不一致的副本。
    """

    #: 模型是否真的产出了不同文本。False 时不要在前端把 `full_prose` 标成"精修后"。
    changed: bool = False
    #: 第几轮手动精修（从 1 开始）。
    round: int = 1
    before_words: int = 0
    after_words: int = 0
    #: 这一轮被要求修的检查项（精修前未过的那些）。
    targeted_checks: list[str] = Field(default_factory=list)
    #: 复检后仍未过的检查项。
    remaining_checks: list[str] = Field(default_factory=list)
    verdict_before: str = ""
    verdict_after: str = ""
    #: 复检通过时才会跑冷读者；没跑就是空串。
    cold_verdict: str = ""
    #: 这一轮走的是哪条路：`edits`（定点改写，病灶外零改动）/ `whole_text`（兜底全文重写）。
    mode: str = ""
    #: 定点编辑的审计记录（check_id / op / anchor 摘要）。前端据此显示"改了哪几处"。
    edits_applied: list[dict] = Field(default_factory=list)
    #: 被丢弃的编辑（锚点在正文里找不到、或与另一处编辑重叠）。
    edits_skipped: list[dict] = Field(default_factory=list)
    #: 全文重写兜底时，落在病灶之外的改动（按句）。定点模式恒为空。
    off_target: list[str] = Field(default_factory=list)
    #: 护栏拦下的原因。非空表示这一稿被拒绝、原稿已保留（`changed` 必为 False）。
    guard: str = ""
    #: 未过闸精稿落库（`_save_rejected_draft`）是否成功。`None` 表示这一轮没走
    #: 这条路径（复检通过 / 被护栏拦下 / 无改动）；`False` 表示落库失败，正文只
    #: 在当前会话内存里，`note` 里会明说，不许假装存好了。
    rejected_draft_saved: bool | None = None
    #: 给作者看的一句话结论。
    note: str = ""


# ===========================================================================
# 5. Chapter Execution & Autopilot 交互契约
# ===========================================================================

from app.schemas.runtime_state import ChapterReconciliationOutput


class TurnUpdateView(BaseModel):
    """一回合已落地的实质状态变化摘要（供前端「本回合更新」折叠条）。

    为什么单独给一份而不是让前端从 `state_deltas` 自己数：
    `state_deltas` 是状态引擎的输入（含 `affinity_delta=0` 之类空操作），
    这里只留**真的变了**的东西，并在生成那一刻就按展示口径裁剪好。
    """

    inventory: list[dict[str, Any]] = Field(default_factory=list)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    knowledge: list[dict[str, Any]] = Field(default_factory=list)
    characters: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def total(self) -> int:
        return (
            len(self.inventory)
            + len(self.relationships)
            + len(self.knowledge)
            + len(self.characters)
        )


class TurnExecutionRecord(BaseModel):
    """单回合推进与正文留痕"""

    turn_no: int
    selected_option: DirectorOptionV3
    scene_text: str
    word_count: int
    state_deltas: StateDeltasV3 = Field(default_factory=StateDeltasV3)
    #: 本回合真的发生了的更新（道具 / 关系 / 情报 / 角色状态）。
    #: 与 `state_deltas` 区分：后者是引擎输入，含无变化的占位项。
    updates: TurnUpdateView | None = None
    timeline_summary: str = ""
    #: 节拍账本里的"结果"（短，≤120 字）。摘要先行模式下 `timeline_summary` 是整段
    #: 场景摘要（300+ 字），直接当"结果"会把账本撑成正文，所以单独存一份短的。
    #: 断点恢复时优先读它，老记录没有这个字段就退回截断的 `timeline_summary`。
    beat_result: str = ""
    #: 选后单线推演的原始结果。`state_deltas` 是它经状态引擎转译后的形态，
    #: 而这里留着 beat 与代价——重放、对账、断点恢复都要看"当时到底演了什么"。
    resolution: TurnResolutionV3 | None = None
    #: 这一拍踩中的局面要素（旧记录没有这个字段，读的时候按空集处理）
    fulfills_affordance_ids: list[str] = Field(default_factory=list)


class PressureCostView(BaseModel):
    """本章可用代价的一张牌。"""

    cost_id: str = ""
    action: str = ""
    cost: str = ""
    irreversible: bool = False
    #: 这一章里已经打过（同一章内不重复用同一张牌）
    spent: bool = False


class PressureClockView(BaseModel):
    """本章的倒计时。剩余为 0 表示已到期。"""

    clock_id: str = ""
    name: str = ""
    remaining: float = 0.0
    total_hours: float = 0.0
    visible_signal: str = ""
    on_expire: str = ""


class PressureSpentView(BaseModel):
    """已经打过的牌（三元组）。"""

    turn_no: int = 0
    actor: str = ""
    method: str = ""
    cost: str = ""


class PressureEscalationView(BaseModel):
    """压力不足时按序启用的升级步骤。"""

    level: int = 1
    trigger: str = ""
    new_pressure: str = ""
    new_cost: str = ""


class PressurePackView(BaseModel):
    """L1 章级压力包：这一章"谁在拦 / 怎么拦 / 让主角付什么 / 还剩多久"。

    以前只存在于 `plan_snapshot` 里，界面上是一段静态说明文字——作者看不到
    自己这本书到底有哪些对手、哪些代价、倒计时还剩多少，也就无从判断
    Director 是不是在拿同一张牌反复打。
    """

    chapter_no: int = 0
    antagonist_id: str = ""
    #: 对手名。取自 L0 canon；认不出 id 时退回 id 本身，不猜。
    antagonist_name: str = ""
    antagonist_want: str = ""
    antagonist_intent: str = ""
    #: 环境压力（"这本书里什么会要人命"），来自 L0 的 genre_kill_rules
    kill_rules: list[str] = Field(default_factory=list)
    clock: Optional[PressureClockView] = None
    costs: list[PressureCostView] = Field(default_factory=list)
    spent: list[PressureSpentView] = Field(default_factory=list)
    escalation_ladder: list[PressureEscalationView] = Field(default_factory=list)
    #: 下一级升级（本章常规代价用完后必须升级到这一档）
    next_escalation: Optional[PressureEscalationView] = None
    required_material: list[str] = Field(default_factory=list)
    #: 牌打完、阶梯也用完。此时 Director 无法再从矩阵取组合。
    exhausted: bool = False


class ChapterExecutionContextView(BaseModel):
    """章节当前回合推演全景视界"""
    project_id: str
    chapter_id: str
    chapter_no: int
    working_title: str
    current_turn: int
    estimated_turns: int
    target_word_count: int
    #: 平台口径（含标点、去空白），与 target_word_count 同一把尺子
    current_chars: int
    #: 读者口径（汉字数）。两个都返回，前端才不会拿一个数当另一个数用。
    current_hanzi: int = 0
    turn_budget: int
    #: 本章还没碰过的局面要素（无序的岔口）。键名沿用旧形状供前端读取；
    #: 语义已变——它们是"桌上有什么"，不是"必须按顺序完成的路标"。
    pending_waypoints: list[dict[str, Any]] = Field(default_factory=list)
    completed_waypoints: list[dict[str, Any]] = Field(default_factory=list)
    freedom_space: str = ""
    #: 章末钩子（旧字段，只剩 hook_type；hook_target 已不再产生）。
    exit_hook: dict[str, Any] = Field(default_factory=dict)
    #: 本章商业护栏：字数窗 / 对白配比 / 开篇要求 / 章末钩子**性质标准**。
    commercial_guardrails: dict[str, Any] = Field(default_factory=dict)
    current_options: list[DirectorOptionView] = Field(default_factory=list)
    turn_history: list[TurnExecutionRecord] = Field(default_factory=list)
    #: 本章已演过的拍（P1-7 节拍账本）。前端可以拿它做"本章剧情线"侧栏，
    #: 也是提交时 `expected_state_version` 的对照物。
    beats: list[dict[str, Any]] = Field(default_factory=list)
    #: 本章执行上下文版本：每完成一回合 +1。提交时回传做乐观锁，防双击渲染两遍。
    state_version: int = 0
    full_prose: str = ""
    #: 摘要先行模式：逐回合只产出场景摘要，正文在整章末尾一次渲染。
    #: `prose_rendered=False` 表示 `full_prose` 里现在装的是**摘要**，不是正文。
    scene_summaries: list[dict[str, Any]] = Field(default_factory=list)
    prose_rendered: bool = True
    #: P2：本章策略（目标 / 冲突 / 锚点 / 场景功能位 / 钩子指向）。
    #: 没有策略时后端会确定性地派生一份，所以前端不必处理 None。
    chapter_strategy: Optional[dict[str, Any]] = None
    #: 作者待选的三组策略。`strategy_pending_selection=True` 时前端应先展示选择器，
    #: 此时 `current_options` 必然为空（场景要等策略定了才有意义）。
    strategy_options: list[dict[str, Any]] = Field(default_factory=list)
    strategy_source: Literal["derived", "llm", "user"] = "derived"
    strategy_pending_selection: bool = False
    #: 策略已定、但首批场景方案没生成出来时的一句话原因。
    #:
    #: 以前这种情况整个请求返回 422，前端把响应丢掉，页面还停在"选策略"那一屏——
    #: 作者看到的就是"点了没反应"，而服务端的策略其实已经存下来了（刷新才看得出）。
    #: 现在把"策略选好了"和"场景方案没生成"分开报告：前者成功，后者带原因返回，
    #: 前端就地显示并提供重试。
    option_generation_error: str = ""
    #: L1 章级压力包（对抗者 / 手段 / 代价 / 倒计时 / 已打过的牌）。
    #: None = 这本书没有 L0 压力法则，或本章压力包不可玩——此时 Director 退回
    #: v3.0 行为（不从矩阵取组合）。界面据此隐藏压力卡片，而不是显示一张空壳。
    pressure: Optional[PressurePackView] = None
    #: P3：锚点池与它们的实时状态（窗口 / 是否已落地 / 窗口是否已过）。
    anchor_pool: list[dict[str, Any]] = Field(default_factory=list)
    anchor_states: list[dict[str, Any]] = Field(default_factory=list)
    #: 章末结算：哪些锚点没落地、哪些被替代项顶上了、哪些转成了章末压力。
    #: 只在章节收尾后才有值——中途结算没有意义（窗口还没走完）。
    anchor_closure: Optional[dict[str, Any]] = None
    #: P3：收敛状态。`slack` 是"当前这场之后还剩几场"，`mode` 决定三个选项
    #: 必须满足什么（free / advance / converge）。
    convergence: Optional[dict[str, Any]] = None
    #: v4.0 收尾判定：字数窗口 + 钩子就绪 + 回合软预算。
    #: `can_close=False` 时 `reason` 说明还差什么，前端据此告诉作者「这一场还不能收章」。
    exit_state: Optional[dict[str, Any]] = None
    #: 本章最终是按什么收的：正常收尾（字数进窗口且钩子成立）还是强制收尾。
    #: 强制收尾必须显示原因，静默切章会让作者以为正文写坏了。
    chapter_exit: Optional[dict[str, Any]] = None
    #: v4.0：本章上场角色的「最小演出卡」缺口（外貌 / 声线 / 记忆点）。
    #: 空列表表示可以直接写；非空时建议先补，否则正文会现编，下一章就对不上。
    performance_gaps: list[dict[str, Any]] = Field(default_factory=list)
    #: 本章定稿后服务端续排的下一章（`{created, chapter_id, chapter_no, source, error?}`）。
    #: 建书只排当前章，所以「下一章在哪」必须由结算来回答；`source` 非 `generated`
    #: 时 `error` 说明为什么没排出来——静默没有下一章比报错更糟。
    next_chapter: Optional[dict[str, Any]] = None
    #: 本章定稿后幕 / 卷指针的推进结果：
    #: `{volume_closed, next_volume, arc_advanced, graduation_pending}`。
    #: 封卷与换幕是作者必须看见的事——静默换卷会让他在书架里找不到刚写完的那一卷。
    pointer_advance: Optional[dict[str, Any]] = None
    #: `needs_human` 是 v4.0 新增：闸门两轮不过时停在这里，等作者重出或人工放行。
    #: 不扩这个 Literal，赋值当场就是 ValidationError（§18-B4）。
    status: Literal[
        "in_progress", "turns_completed", "reviewed", "finalized", "needs_human"
    ] = "in_progress"
    review_result: Optional[ChapterReviewOutputV3] = None
    #: 闸门结果快照：{verdict, route, failed_checks, must_add, override}
    gate_detail: Optional[dict[str, Any]] = None
    #: 方案 §十二：这次成稿用的写作上下文版本（基线 / 契约 / Bible / Director / 提示词）。
    #: 只记版本号，不记风格报告正文——报告可能上万字，塞进上下文视图会让前端每次
    #: 轮询都拉一遍，也已经随 `chapter_versions` 的历史快照一起保存了。
    writing_context_version: Optional[dict[str, Any]] = None
    editor_result: Optional[ChapterEditorResult] = None
    #: 作者手动「AI 一键精修」的结果。只有点过按钮才有值，闸门自动闭环不会写它。
    refine_result: Optional[ChapterRefineResult] = None
    #: 统一编辑器的「AI 精修建议」。只有点过按钮才有值；不落库、不自动保存，
    #: 作者看过（可再手改）后自己点保存，才走 polish 的事实对账落新版本。
    edit_proposal: Optional[StyleEditorView] = None
    reconciliation_result: Optional[ChapterReconciliationOutput] = None
    chapter_snapshot: Optional[dict[str, Any]] = None
    is_committed: bool = False
    #: 本章所在的沙盒舞台（v5.0）。`None` = 旧章节，导演台按章节目标推演。
    #: 导演台要能显示「这一关的边界 / 出口 / 时钟 / 已发现的线索」，
    #: 作者才知道自己不是在走一条被写死的路。
    sandbox: Optional[dict[str, Any]] = None
    #: 角色 ID → 展示名（只含有名字的条目）。
    #:
    #: 视界里很多字段带的是结构层主键：结算回执的 `character_reconciliations[].character_id`、
    #: 物资变化的 `owner_character_id`、认知获取的 `character_id`。这些主键对作者没有
    #: 意义（`char_mengliu` 不是人名），但前端自己拼不出映射——Bible 不在它手上。
    #: 所以由后端给一张表，认不出的 id 前端原样显示，谁也不编名字。
    character_names: dict[str, str] = Field(default_factory=dict)


class SelectAndRenderTurnRequest(BaseModel):
    """选择导演方案（或提交自定义方案）并生成本回合正文"""
    option_id: Optional[str] = None
    custom_option: Optional[DirectorOptionV3] = None
    #: 乐观锁：上一次 `ChapterExecutionContextView.state_version`。
    #: 不传则退化为旧行为（不做幂等校验），老前端不受影响。
    expected_state_version: Optional[int] = None


class AutopilotRunRequest(BaseModel):
    """自动巡航跑完全章请求"""
    max_edits: int = Field(default=1, ge=0, le=3)


class AutopilotRunResponse(BaseModel):
    """自动巡航跑完全章返回"""
    chapter_id: str
    chapter_no: int
    turns_executed: int
    final_word_count: int
    #: 汉字数（读者感知的字数）与可直接展示的标签
    #: `1791 字（平台计 2193，含标点）`。final_word_count 保持平台口径不变。
    final_hanzi_count: int = 0
    final_word_count_label: str = ""
    final_prose: str
    review_result: ChapterReviewOutputV3
    editor_result: Optional[ChapterEditorResult] = None
    turn_history: list[TurnExecutionRecord] = Field(default_factory=list)
    reconciliation_result: Optional[ChapterReconciliationOutput] = None
    chapter_snapshot: Optional[dict[str, Any]] = None
    is_committed: bool = True


