"""Contract v2.0 服务层：确定性代码编译 + 轻量 LLM 语义护栏提炼。"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed

from app.schemas.contract_v2 import (
    ChapterObligation,
    CharacterVoiceGuard,
    DialogueStyleSpec,
    EmotionalExpressionSpec,
    ForeshadowWindow,
    NarrativeVoiceSpec,
    PacingStyleSpec,
    ProseStyleSpec,
    RuleCeiling,
    SecrecyGuard,
    SemanticGuardrailsLLMOutput,
    StoryContractV2,
    StructuralObligations,
    StyleAndToneGuard,
    TimelineGuard,
)
from app.services.model_gateway import model_gateway
from app.services.prompt_format import render_block

logger = logging.getLogger("noveldirector.contract_v2")

CONTRACT_GUARDRAILS_SYSTEM_PROMPT = """你是商业网络小说的创作契约编译专家（Guardrail Compiler）。

## 任务
根据已确认的 Story Kernel 与 Novel Bible，提炼两部分不可由程序机械生成的“可执行创作护栏”：
1. 人物防 OOC 护栏（character_voice_guards）：把每个角色的性格与语言指纹转化为具体的“必须体现”和“严禁违背”条款。
2. 文风与基调护栏（style_and_tone_guard）：把题材基调与表达要求转化为**分层的**、可检查的写作动作。

## 核心原则
- 严禁复述设定正文，只写“下游写手必须怎么做 / 绝对不能怎么做”。
- 护栏必须极具操作性：禁止出现“保持节奏”、“平衡氛围”等无法判定对错的空泛口号。
- 严格检查 Kernel、Bible 与 Genesis 之间是否存在逻辑冲突；若无冲突，baseline_conflict_warnings 返回 []。

## StyleAndToneGuard Generation Rules
你需要根据作者提供的创意意图、Story Kernel、Novel Bible 和 Planning 信息，生成当前小说专属的 StyleAndToneGuard。
StyleAndToneGuard 用于定义本小说的语言表达、叙述风格、人物对白特点和节奏倾向。

生成要求：
1. 只生成与当前小说有关的项目级风格配置。
2. 不得生成平台通用写作质量规则（WQ-01~WQ-08 由系统固定维护，不在这里重复）。
3. 不得生成或改写 Anti-AI 规则（它们同样属于系统基线）。
4. 不得将一般性的写作常识重复填入 project_specific_avoidances。
5. 不得将人物具体的语言习惯重复写入项目级风格配置，应保留在人物 VoiceProfile 中。
6. 不得将场景级的临时风格要求写入项目级配置。
7. 只根据已有信息推断风格偏好，不得为了填满字段而创造不存在的要求。
8. 对于没有明确依据的内容，允许留空字符串或空数组。
9. 如果项目风格需要对系统通用写作原则作出例外，必须明确引用对应的 rule_id（WQ-01~WQ-08），
   并说明适用原因和范围；不得引用不存在的 rule_id。
10. 所有推断内容必须保留原始来源和审批状态，未经作者确认不得自动成为已确认的项目风格约束。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏与额外解释）：
{
  "character_voice_guards": [
    {
      "character_id": "string（严格匹配 Bible.characters.character_id）",
      "character_name": "string（严格匹配 Bible.characters.name）",
      "must_reflect": ["string（1~3条具体行为或说话特征）"],
      "forbidden_ooc": ["string（1~3条与人设违背的禁止表现）"]
    }
  ],
  "style_and_tone_guard": {
    "tone_rules": ["string（1~4条具体的场面描写/对话/情绪呈现约束）"],
    "banned_jargon_or_cliches": ["string（应避免的破坏基调词类或AI套路）"],
    "narrative_voice": {
      "narrative_tone": "string（如：轻松、惊悚、带黑色幽默）",
      "narrative_distance": "close | medium | far",
      "narrator_personality": "string（叙述者姿态，如：克制，不替读者解释）",
      "emotional_attitude": "string（情绪随场景变化的方式）"
    },
    "prose_style": {
      "sentence_rhythm": "string",
      "paragraph_rhythm": "string",
      "description_density": "sparse | moderate | dense",
      "figurative_language": "string",
      "language_preference": "string"
    },
    "dialogue_style": {
      "naturalness": "string",
      "character_distinction": "string",
      "exposition": "string（对白承担设定解释的程度与方式）",
      "dialogue_rhythm": "string"
    },
    "emotional_expression": {
      "preferred_methods": ["action", "dialogue", "specific_details", "internal_thought"],
      "principle": "string",
      "psychological_description": "string"
    },
    "pacing_style": {
      "description": "string",
      "dialogue": "string",
      "suspense": "string"
    },
    "genre_expression": {
      "humor": "string",
      "horror": "string",
      "notes": ["string"]
    },
    "project_specific_avoidances": ["string（仅本书特有的禁忌，不要写通用写作常识）"],
    "baseline_exceptions": [
      {"rule_id": "WQ-01~WQ-08 之一", "reason": "string", "scope": "scene | chapter | book"}
    ]
  },
  "baseline_conflict_warnings": ["string（仅在发现上游设定自相矛盾时填写，否则 []）"]
}
"""

CONTRACT_GUARDRAILS_USER_PROMPT = """## 基调与创意边界（Kernel）
- 题材与基调：{story_identity}
- 风格落地方式：{tone_execution}
- 主角底色：{protagonist_temperament}
- 创作风险提醒：{execution_risks}
- 禁止事项：{must_avoid}

## 人物与关系基线（Bible）
{characters_and_relationships_json}

## 开局时间线边界（Genesis）
- 开局锚点：{opening_anchor_label}
- 尚未发生的事件：{excluded_events}

请编译语义创作护栏 JSON。
"""


def _dict_get(obj: Any, path: str, default: Any = None) -> Any:
    """安全地沿着属性或字典路径读取值。"""
    current = obj
    for part in path.split("."):
        if current is None:
            return default
        if isinstance(current, dict):
            current = current.get(part, default)
        elif hasattr(current, part):
            current = getattr(current, part, default)
        else:
            return default
    return current


def build_guardrails_prompt(
    kernel: Any,
    bible: Any,
    genesis: Any,
) -> str:
    # 提取 Kernel 信息
    story_identity = _dict_get(kernel, "story_identity")
    identity_str = json.dumps(story_identity, ensure_ascii=False) if isinstance(story_identity, dict) else str(story_identity or "")
    tone_execution = _dict_get(kernel, "story_identity.tone_execution", "")
    if not tone_execution:
        tones = _dict_get(kernel, "story_identity.narrative_tone", [])
        tone_execution = ", ".join(tones) if isinstance(tones, list) else str(tones or "")
    protagonist_temperament = _dict_get(kernel, "protagonist_core.temperament", "")
    if not protagonist_temperament:
        protagonist_temperament = _dict_get(kernel, "protagonist_core.core_motivation", "")
    execution_risks = _dict_get(kernel, "commercial_positioning.execution_risks", [])
    if not execution_risks:
        execution_risks = _dict_get(kernel, "creative_boundaries.must_avoid", [])
    must_avoid = _dict_get(kernel, "creative_boundaries.must_avoid", [])

    # 提取 Bible 人物与关系
    characters = _dict_get(bible, "characters", [])
    relationships = _dict_get(bible, "relationships", [])
    if hasattr(characters, "model_dump"):
        characters = [c.model_dump(mode="json") if hasattr(c, "model_dump") else c for c in characters]
    if hasattr(relationships, "model_dump"):
        relationships = [r.model_dump(mode="json") if hasattr(r, "model_dump") else r for r in relationships]
    # 紧凑 DSL：人物档案在 indent=2 下每条占 8~12 行，压成一行记录后
    # 信息量不变，token 掉一半以上。
    char_rel_json = render_block({"characters": characters, "relationships": relationships})

    # 提取 Genesis 边界
    anchor_label = _dict_get(genesis, "opening_anchor_label", "")
    if not anchor_label:
        anchor_label = _dict_get(genesis, "selected_anchor.label", "开局切入点")
    excluded_events = _dict_get(genesis, "excluded_events", [])
    if not excluded_events:
        excluded_events = _dict_get(genesis, "selected_anchor.excluded_events", [])

    return CONTRACT_GUARDRAILS_USER_PROMPT.format(
        story_identity=identity_str,
        tone_execution=str(tone_execution),
        protagonist_temperament=str(protagonist_temperament),
        execution_risks=json.dumps(execution_risks, ensure_ascii=False) if isinstance(execution_risks, list) else str(execution_risks),
        must_avoid=json.dumps(must_avoid, ensure_ascii=False) if isinstance(must_avoid, list) else str(must_avoid),
        characters_and_relationships_json=char_rel_json,
        opening_anchor_label=str(anchor_label),
        excluded_events=json.dumps(excluded_events, ensure_ascii=False) if isinstance(excluded_events, list) else str(excluded_events),
    )


def _fallback_semantic_guardrails(bible: Any, kernel: Any) -> SemanticGuardrailsLLMOutput:
    """当 LLM 不可用或降级时的兜底语义护栏。

    兜底值必须**说出来**：一本惊悚幽默和一本甜宠拿到同一份护栏，作者不该
    在不知情的情况下继续写。所以这里打 warning，而不是静默返回。
    """
    logger.warning(
        "契约语义护栏使用降级兜底值（LLM 未产出或调用失败）：文风护栏为通用默认，非本书专属"
    )
    characters = _dict_get(bible, "characters", [])
    guards: list[CharacterVoiceGuard] = []
    for c in characters:
        cid = _dict_get(c, "character_id") or "c_unknown"
        name = _dict_get(c, "name") or "未命名角色"
        personality = _dict_get(c, "personality") or "性格鲜明"
        speech_style = _dict_get(c, "speech_style") or "符合身份口吻"
        guards.append(
            CharacterVoiceGuard(
                character_id=cid,
                character_name=name,
                must_reflect=[f"体现性格：{personality}", f"台词语气：{speech_style}"],
                forbidden_ooc=[f"禁止出现严重脱离 {personality} 的言行表现"],
            )
        )
    if not guards:
        guards.append(
            CharacterVoiceGuard(
                character_id="c_protagonist",
                character_name="主角",
                must_reflect=["坚韧、目标导向的行动逻辑"],
                forbidden_ooc=["禁止毫无由来的圣母心或情绪崩溃"],
            )
        )

    return SemanticGuardrailsLLMOutput(
        character_voice_guards=guards,
        style_and_tone_guard=StyleAndToneGuard(
            tone_rules=["注重当下场景动作与感官细节", "对话符合角色阶层与性格，拒绝机械口癖"],
            banned_jargon_or_cliches=["AI套话", "千篇一律的感叹词"],
            # 降级兜底不配置阈值：没配 = 不拿平台默认值偷偷拦稿（见 gate.style_check）。
            # 这里是"文风护栏生成失败"，不是"作者确认过这本书要多少对白"。
            narrative_voice=NarrativeVoiceSpec(
                narrative_tone=", ".join(
                    str(t)
                    for t in (_dict_get(kernel, "story_identity.narrative_tone", []) or [])
                    if str(t).strip()
                )
                or "",
                narrator_personality="克制，不替读者解释情绪与意义",
            ),
            prose_style=ProseStyleSpec(
                sentence_rhythm="长短句自然交替",
                description_density="moderate",
                figurative_language="允许自然使用比喻，避免刻意堆叠",
            ),
            dialogue_style=DialogueStyleSpec(
                naturalness="允许不完整表达、停顿和打断",
                character_distinction="不同人物具有可辨识的语言特征",
                exposition="避免对白承担过多设定解释",
            ),
            emotional_expression=EmotionalExpressionSpec(
                principle="避免重复解释已经表现出来的情绪",
            ),
            pacing_style=PacingStyleSpec(
                suspense="通过信息差、风险和未知后果建立",
            ),
        ),
        baseline_conflict_warnings=[],
    )


async def extract_semantic_guardrails(
    session: Optional[AsyncSession],
    user_id: Optional[str],
    kernel: Any,
    bible: Any,
    genesis: Any,
) -> SemanticGuardrailsLLMOutput:
    """调用 LLM 提炼人物防 OOC 护栏与文风基调护栏。"""
    user_content = build_guardrails_prompt(kernel, bible, genesis)
    fallback = _fallback_semantic_guardrails(bible, kernel)

    response = await model_gateway.chat_completion(
        node="contract",
        messages=[
            {"role": "system", "content": CONTRACT_GUARDRAILS_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        session=session,
        user_id=user_id,
        prompt_template="contract_semantic_guardrails",
        prompt_version="v2",
        temperature=0.2,
        max_tokens=16384,
        response_format={"type": "json_object"},
        schema_validator=SemanticGuardrailsLLMOutput,
        fallback_fn=lambda: fallback.model_dump(mode="json"),
    )
    if response and response.parsed_json:
        if isinstance(response.parsed_json, SemanticGuardrailsLLMOutput):
            return response.parsed_json
        try:
            return SemanticGuardrailsLLMOutput.model_validate(response.parsed_json)
        except Exception as e:
            raise HardValidationFailed(f"契约语义护栏校验失败: {e}") from e

    if response and response.provider == "fake":
        return fallback

    raise HardValidationFailed("契约语义护栏: 模型未返回有效契约护栏结构，请点击重试")


def compile_baseline_contract(
    kernel: Any,
    bible: Any,
    genesis: Any,
    llm_guards: Optional[SemanticGuardrailsLLMOutput] = None,
    opening: Any = None,
) -> StoryContractV2:
    """Phase 1: Baseline 契约代码确定性编译。

    硬约束 100% 由代码组装，语义护栏来自 LLM 或兜底。
    """
    if llm_guards is None:
        llm_guards = _fallback_semantic_guardrails(bible, kernel)

    # 提取里程碑正文映射表（支持 M5 -> M5：xxxxx）
    milestones = _dict_get(opening, "story_milestones", []) or []
    if not milestones:
        milestones = _dict_get(genesis, "story_milestones", []) or []
    if not milestones:
        milestones = _dict_get(genesis, "selected_anchor.story_milestones", []) or []

    milestone_map: dict[str, str] = {}
    for m in milestones:
        if isinstance(m, dict) and m.get("milestone_id") and m.get("summary"):
            milestone_map[str(m["milestone_id"]).strip()] = str(m["summary"]).strip()
        elif hasattr(m, "milestone_id") and hasattr(m, "summary"):
            milestone_map[str(m.milestone_id).strip()] = str(m.summary).strip()

    def _resolve_event_desc(evt_item: Any) -> str:
        s = str(evt_item).strip()
        if s in milestone_map:
            return f"{s}：{milestone_map[s]}"
        return s

    # 1. 时间线禁区：Genesis.excluded_events -> TimelineGuard
    excluded_events = _dict_get(genesis, "excluded_events", [])
    if not excluded_events:
        excluded_events = _dict_get(genesis, "selected_anchor.excluded_events", [])
    if not excluded_events:
        excluded_events = _dict_get(genesis, "selected_anchor.excluded_milestone_ids", [])
    timeline_guards = [
        TimelineGuard(
            guard_id=f"tg_{idx + 1}",
            event_description=_resolve_event_desc(evt),
            unlocked=False,
            blocking_rule=f"在事件「{_resolve_event_desc(evt)}」正式发生并提交前，严禁将其结果或后继认知写入当前状态或正文。",
            applicable_phases=["planning", "director", "narrator"],
        )
        for idx, evt in enumerate(excluded_events or [])
    ]

    def _normalize_reveal_stage(val: Any) -> str:
        s = str(val or "").strip().lower()
        if s in {"early", "mid", "late", "climax", "finale"}:
            return s
        if "climax" in s or "高潮" in s:
            return "climax"
        if "final" in s or "大结局" in s or "尾声" in s or "结局" in s:
            return "finale"
        if "early" in s or "前" in s or "开局" in s:
            return "early"
        if "mid" in s or "中" in s:
            return "mid"
        return "late"

    # 2. 剧透保密锁：Bible.mystery_registry -> SecrecyGuard
    mystery_registry = _dict_get(bible, "mystery_registry", []) or []
    secrecy_guards = [
        SecrecyGuard(
            mystery_id=str(_dict_get(m, "mystery_id")),
            reveal_stage=_normalize_reveal_stage(_dict_get(m, "reveal_stage")),
            must_hide_items=list(_dict_get(m, "must_hide_until_reveal", []) or []),
            unlocked=False,
        )
        for m in mystery_registry
        if _dict_get(m, "must_hide_until_reveal")
    ]

    # 3. 规则与能力上限：Bible.world.world_rules & power_systems -> RuleCeiling
    world_rules = _dict_get(bible, "world.world_rules", []) or _dict_get(bible, "world_rules", []) or []
    power_systems = _dict_get(bible, "power_systems", []) or []

    rule_ceilings: list[RuleCeiling] = []
    for r in world_rules:
        rid = str(_dict_get(r, "rule_id") or "wr_unknown")
        rname = str(_dict_get(r, "name") or "世界规则")
        rdesc = str(_dict_get(r, "description") or "")
        rule_ceilings.append(RuleCeiling(source_id=rid, name=rname, constraint=rdesc))

    for p in power_systems:
        pid = str(_dict_get(p, "system_id") or "ps_unknown")
        pname = str(_dict_get(p, "name") or "能力体系")
        limits = _dict_get(p, "limitations_and_costs", []) or []
        constraint_text = "; ".join(limits) if limits else f"规则待定，禁止越界设定 {pname}"
        rule_ceilings.append(RuleCeiling(source_id=pid, name=pname, constraint=constraint_text))

    # 4. 开放未定边界：Bible.unresolved_items
    unresolved_items = _dict_get(bible, "unresolved_items", []) or []
    open_fields = [
        f"{_dict_get(u, 'domain')}.{_dict_get(u, 'field')}: {_dict_get(u, 'reason')}"
        for u in unresolved_items
    ]

    # 5. Kernel 创意边界
    must_preserve = list(_dict_get(kernel, "creative_boundaries.must_preserve", []) or [])
    must_avoid = list(_dict_get(kernel, "creative_boundaries.must_avoid", []) or [])

    return StoryContractV2(
        contract_version="2.0",
        contract_stage="baseline",
        timeline_guards=timeline_guards,
        secrecy_guards=secrecy_guards,
        rule_ceilings=rule_ceilings,
        must_preserve=must_preserve,
        must_avoid=must_avoid,
        open_undecided_fields=open_fields,
        character_voice_guards=llm_guards.character_voice_guards,
        style_and_tone_guard=llm_guards.style_and_tone_guard,
        structural_obligations=None,
    )


def upgrade_to_structural_contract(
    baseline: StoryContractV2,
    bible_v1: Any,
    architecture: Any,
    plan: Any,
    new_char_guards: Optional[list[CharacterVoiceGuard]] = None,
) -> StoryContractV2:
    """Phase 2 (Structural) 增量编译。

    Architecture + Plan + Bible Sync 完成后确定性升级，无需重写 Baseline。
    """
    plan_chapters = _dict_get(plan, "chapters", []) or []
    chapter_obs: list[ChapterObligation] = []
    for ch in plan_chapters:
        c_no = int(_dict_get(ch, "chapter_no") or 1)
        raw_wp = _dict_get(ch, "waypoints", []) or []
        wp_list: list[str] = []
        for w in raw_wp:
            if isinstance(w, dict) and "objective" in w:
                wp_list.append(str(w["objective"]))
            elif hasattr(w, "objective"):
                wp_list.append(str(w.objective))
            elif isinstance(w, str):
                wp_list.append(w)
        if not wp_list:
            raw_mh = _dict_get(ch, "must_happen", []) or []
            wp_list = [str(x) for x in raw_mh if str(x).strip()]
        # 去重
        dedup_wp = list(dict.fromkeys(x for x in wp_list if x.strip()))
        hook = str(
            _dict_get(ch, "exit_hook.hook_type")
            or _dict_get(ch, "hook_type")
            or _dict_get(ch, "hook_text")
            or "cliffhanger"
        )
        chapter_obs.append(
            ChapterObligation(
                chapter_no=c_no,
                waypoints=dedup_wp,
                hook_type=hook,
                turn_count_range=(2, 4),
                word_count_min=2000,
                word_count_max=3000,
            )
        )

    # 提取结局要求与边界
    req_resolutions_raw = _dict_get(architecture, "ending_requirements.required_resolutions", []) or []
    required_resolutions = [
        str(_dict_get(r, "question") or _dict_get(r, "topic") or r)
        for r in req_resolutions_raw
    ]

    boundaries_raw = _dict_get(architecture, "ending_requirements.outcome_boundaries", []) or []
    prohibited_endings = [
        str(_dict_get(b, "description") or b)
        for b in boundaries_raw
        if _dict_get(b, "boundary_type") == "prohibited"
    ]

    causal_chain_raw = _dict_get(architecture, "story_spine.core_causal_chain", []) or []
    causal_order_chain = [
        str(_dict_get(s, "content") or s)
        for s in causal_chain_raw
    ]

    # 提取伏笔窗口
    foreshadow_windows_raw = _dict_get(plan, "foreshadow_windows", []) or []
    foreshadow_windows: list[ForeshadowWindow] = []
    for f in foreshadow_windows_raw:
        if isinstance(f, ForeshadowWindow):
            foreshadow_windows.append(f)
        elif isinstance(f, dict):
            foreshadow_windows.append(
                ForeshadowWindow(
                    foreshadow_id=str(f.get("foreshadow_id") or "f_unknown"),
                    description=str(f.get("description") or ""),
                    plant_by_chapter=int(f.get("plant_by_chapter", 1)),
                    no_reveal_before_chapter=int(f.get("no_reveal_before_chapter", 2)),
                    close_by_chapter=int(f["close_by_chapter"]) if f.get("close_by_chapter") is not None else None,
                )
            )

    structural = StructuralObligations(
        required_resolutions=required_resolutions,
        prohibited_endings=prohibited_endings,
        causal_order_chain=causal_order_chain,
        foreshadow_windows=foreshadow_windows,
        chapter_obligations=chapter_obs,
    )

    updated = baseline.model_copy(deep=True)
    updated.contract_stage = "structural"
    updated.structural_obligations = structural

    # 同步追加 Bible Sync 后新增的角色护栏
    if new_char_guards:
        existing_char_ids = {g.character_id for g in updated.character_voice_guards}
        for cg in new_char_guards:
            if cg.character_id not in existing_char_ids:
                updated.character_voice_guards.append(cg)

    return updated
