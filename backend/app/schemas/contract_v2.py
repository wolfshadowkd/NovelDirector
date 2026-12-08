"""Contract v2.0 数据结构定义（混合编译架构 + Baseline / Structural 两阶段模型）。

将结构化的硬约束 100% 由代码确定性编译，LLM 仅负责提炼“人物防 OOC 护栏”与“基调/禁词防线”。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

EnforcementPhase = Literal["architecture", "planning", "director", "actor", "narrator", "reviewer"]
RuleSeverity = Literal["blocking", "warning"]


class TimelineGuard(BaseModel):
    """基于开局卡 `scope` 与 Genesis t=0 状态编译的时间线禁区"""
    guard_id: str
    event_description: str            # 例如：“好友为救主角牺牲”
    unlocked: bool = False            # 运行时该事件未正式提交(commit)前为 False
    blocking_rule: str                # 未解锁前，禁止把该事件结果写入状态或正文
    applicable_phases: list[EnforcementPhase] = ["planning", "director", "narrator"]


class SecrecyGuard(BaseModel):
    """基于 Bible.mystery_registry 编译的剧透锁"""
    mystery_id: str
    reveal_stage: Literal["early", "mid", "late", "climax", "finale"]
    must_hide_items: list[str]
    unlocked: bool = False


class CharacterVoiceGuard(BaseModel):
    """LLM 提炼的单个角色防 OOC 红线"""
    character_id: str
    character_name: str
    must_reflect: list[str] = Field(min_length=1, max_length=3)   # 语言指纹/核心性格表现
    forbidden_ooc: list[str] = Field(min_length=1, max_length=3)  # 禁止出现的违和行为/台词风格


class NarrativeVoiceSpec(BaseModel):
    """叙述层：谁在讲、离读者多远、用什么态度讲。"""

    narrative_tone: str = ""          # 例：轻松、惊悚、带黑色幽默
    narrative_distance: str = "close"  # close / medium / far
    narrator_personality: str = ""    # 例：克制，不替读者解释情绪
    emotional_attitude: str = ""      # 例：随场景调整，不强制单一情绪


class ProseStyleSpec(BaseModel):
    """语言层：句子与段落的组织方式。"""

    sentence_rhythm: str = ""
    paragraph_rhythm: str = ""
    description_density: str = "moderate"   # sparse / moderate / dense
    figurative_language: str = ""
    language_preference: str = ""


class DialogueStyleSpec(BaseModel):
    """对白层：人物怎么说话、说到什么程度。"""

    naturalness: str = ""
    character_distinction: str = ""
    exposition: str = ""
    dialogue_rhythm: str = ""


class EmotionalExpressionSpec(BaseModel):
    """情绪层：情绪用什么载体呈现。"""

    preferred_methods: list[str] = Field(
        default_factory=lambda: ["action", "dialogue", "specific_details", "internal_thought"]
    )
    principle: str = ""
    psychological_description: str = ""


class PacingStyleSpec(BaseModel):
    """节奏层：什么时候快、什么时候停。"""

    description: str = ""
    dialogue: str = ""
    suspense: str = ""


class GenreExpressionSpec(BaseModel):
    """题材层：这一类型特有的表达方式。"""

    humor: str = ""
    horror: str = ""
    notes: list[str] = Field(default_factory=list)


class BaselineException(BaseModel):
    """对系统级 Writing Quality Baseline 的显式例外。

    只允许引用 Baseline 里真实存在的 rule_id；程序会校验，引用不存在的
    rule_id 直接拒绝——否则"例外"会变成绕开全部质量规则的万能钥匙。
    """

    rule_id: str            # 例：WQ-03
    reason: str = ""
    scope: Literal["scene", "chapter", "book"] = "scene"


class StyleAndToneGuard(BaseModel):
    """项目级文风护栏。

    v2.1 起从"两条自由文本"扩展为分层结构，但**保留原有字段**：
    `tone_rules` / `banned_jargon_or_cliches` 仍被 Narrator / Reviewer /
    Director / arc_blueprint / story_pressure 五个服务直接读取，删字段等于
    同时改五处消费方。新字段全部带默认值，存量契约可以原样反序列化。
    """

    # --- 原有字段（保持权威，不要删）---
    tone_rules: list[str] = Field(min_length=1, max_length=4)             # 可执行的写法要求
    banned_jargon_or_cliches: list[str] = Field(default_factory=list)     # 破坏题材基调的禁词/套话表

    # --- v2.1 分层扩展 ---
    narrative_voice: NarrativeVoiceSpec = Field(default_factory=NarrativeVoiceSpec)
    prose_style: ProseStyleSpec = Field(default_factory=ProseStyleSpec)
    dialogue_style: DialogueStyleSpec = Field(default_factory=DialogueStyleSpec)
    emotional_expression: EmotionalExpressionSpec = Field(
        default_factory=EmotionalExpressionSpec
    )
    pacing_style: PacingStyleSpec = Field(default_factory=PacingStyleSpec)
    genre_expression: GenreExpressionSpec = Field(default_factory=GenreExpressionSpec)
    project_specific_avoidances: list[str] = Field(default_factory=list)
    baseline_exceptions: list[BaselineException] = Field(default_factory=list)

    #: 定量风格指标（比喻密度上限 / 对白占比下限 / 事件数下限）。
    #:
    #: 为什么放在这里而不是留在 `quality/metrics.py` 的 `_THRESHOLDS`：那个字典是
    #: 全项目唯一**真正会拦稿**的风格规则，却是硬编码的 Python 常量，作者在 Contract
    #: 里看不到也改不了。把定性规则放 Contract、定量规则放代码，就等于有两个源——
    #: 改一个，另一个还在按老阈值拦。
    #:
    #: 形状：`{"<章型>": {"simile_per_500": 2.5, "dialogue_ratio": 0.22,
    #: "min_events": 3}}`，章型取 action / dialogue / mixed。
    #: 空字典 = "没有配置"，`style_check()` 不判任何东西（而不是回退到平台默认值拦稿）。
    thresholds: dict[str, dict[str, float]] = Field(default_factory=dict)

    #: 项目级风格的来源与审批痕迹（生成规则第 10 条：推断内容必须保留来源与审批状态）。
    #: 例如 {"source": "kernel.narrative_tone+bible", "status": "pending_author"}。
    provenance: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_baseline_exceptions(self) -> StyleAndToneGuard:
        """例外只能引用真实存在的 Baseline 规则。"""
        if not self.baseline_exceptions:
            return self
        # 延迟导入：schemas 层不依赖 services 层的其余部分，只借用这一张常量表。
        from app.services.quality.baseline import BASELINE_RULE_IDS

        known = set(BASELINE_RULE_IDS)
        unknown = [e.rule_id for e in self.baseline_exceptions if e.rule_id not in known]
        if unknown:
            raise ValueError(
                f"baseline_exceptions 引用了不存在的系统规则：{unknown}（可用：{sorted(known)}）"
            )
        return self

    def render_flat(self) -> str:
        """把分层结构压成一段可注入提示词的短文本。

        为什么需要：五个消费方里只有 Narrator 需要完整分层；其余只需要
        "这本书该写成什么样"的一两句话。让它们各自遍历 8 个子对象，会写出
        五份不一致的拼装逻辑。
        """
        parts: list[str] = []
        if self.narrative_voice.narrative_tone:
            parts.append(f"基调：{self.narrative_voice.narrative_tone}")
        if self.narrative_voice.narrator_personality:
            parts.append(f"叙述者：{self.narrative_voice.narrator_personality}")
        if self.prose_style.sentence_rhythm:
            parts.append(f"句式：{self.prose_style.sentence_rhythm}")
        if self.prose_style.description_density:
            parts.append(f"描写密度：{self.prose_style.description_density}")
        if self.dialogue_style.exposition:
            parts.append(f"对白：{self.dialogue_style.exposition}")
        if self.emotional_expression.principle:
            parts.append(f"情绪：{self.emotional_expression.principle}")
        if self.pacing_style.suspense:
            parts.append(f"悬念：{self.pacing_style.suspense}")
        if self.tone_rules:
            parts.append("写法要求：" + "；".join(self.tone_rules))
        return " | ".join(parts)


class RuleCeiling(BaseModel):
    """基于 Bible.world_rules & power_systems 编译的规则上限"""
    source_id: str
    name: str
    constraint: str


class ForeshadowWindow(BaseModel):
    """Phase 2 (Structural) 增量编译：伏笔履约窗口"""
    foreshadow_id: str
    description: str
    plant_by_chapter: int
    no_reveal_before_chapter: int
    close_by_chapter: int | None = None


class ChapterObligation(BaseModel):
    """Phase 2 (Structural) 增量编译：单章硬约束"""
    chapter_no: int
    waypoints: list[str] = Field(default_factory=list)  # 取代原 must_happen
    hook_type: str = "cliffhanger"
    #: 一章几拍。上限 8：15 拍 / 2000 字 = 133 字一拍，一拍只够写一句动作加一句
    #: 解释，于是每一拍都被迫注水，相邻两拍还会互相复述（第 1 章 74 字逐字重复）。
    #: 8 拍 / 2500 字 ≈ 300 字一拍，才够一次交锋或一次情绪转折。
    turn_count_range: tuple[int, int] = (2, 8)         # 取代固定 7 拍
    word_count_min: int = 2000
    word_count_max: int = 3000

    @model_validator(mode="before")
    @classmethod
    def remap_must_happen(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "must_happen" in data and "waypoints" not in data:
                data = dict(data)
                data["waypoints"] = data["must_happen"]
        return data

    def __init__(self, **data):
        if "must_happen" in data and "waypoints" not in data:
            data["waypoints"] = data["must_happen"]
        super().__init__(**data)

    # 兼容过渡
    @property
    def must_happen(self) -> list[str]:
        return self.waypoints


class StructuralObligations(BaseModel):
    """仅在 Architecture + Plan 完成后增量填充"""
    required_resolutions: list[str] = Field(default_factory=list)
    prohibited_endings: list[str] = Field(default_factory=list)
    causal_order_chain: list[str] = Field(default_factory=list)
    foreshadow_windows: list[ForeshadowWindow] = Field(default_factory=list)
    chapter_obligations: list[ChapterObligation] = Field(default_factory=list)


class SemanticGuardrailsLLMOutput(BaseModel):
    """LLM 仅需输出这一小块语义护栏，其余全部由代码确定性组装"""
    character_voice_guards: list[CharacterVoiceGuard] = Field(min_length=1)
    style_and_tone_guard: StyleAndToneGuard
    baseline_conflict_warnings: list[str] = Field(default_factory=list)


class StoryContractV2(BaseModel):
    contract_version: Literal["2.0"] = "2.0"
    contract_stage: Literal["baseline", "structural"]
    # --- Phase 1: Baseline（代码确定性编译 + 轻量 LLM 护栏）---
    timeline_guards: list[TimelineGuard] = Field(default_factory=list)
    secrecy_guards: list[SecrecyGuard] = Field(default_factory=list)
    rule_ceilings: list[RuleCeiling] = Field(default_factory=list)
    must_preserve: list[str] = Field(default_factory=list)
    must_avoid: list[str] = Field(default_factory=list)
    open_undecided_fields: list[str] = Field(default_factory=list)
    character_voice_guards: list[CharacterVoiceGuard] = Field(default_factory=list)
    style_and_tone_guard: StyleAndToneGuard
    # --- Phase 2: Structural（规划完成后确定性增量合并）---
    structural_obligations: StructuralObligations | None = None
