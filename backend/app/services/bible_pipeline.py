"""Story Bible v3 生成管线：Phase 1 骨架 → Phase 2 分波并发扩写。

调度（对应方案 §三）：

    Wave 1   worlds + rules + power_systems        串行，先立物理与规则基准
    Wave 2A  characters + relationships            并发
    Wave 2B  factions + locations + items          并发
    Wave 2C  mysteries + 常识基线 + 未决决策        并发

三个 Wave 之间互不依赖，因此**并发的是模型调用**；落库一律回到串行，
不共用 `AsyncSession`（SQLAlchemy 的 AsyncSession 不是并发安全的）。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one
from app.schemas.bible_v3 import (
    BIBLE_MODULES,
    CORE_PROFILE_FIELDS,
    MINOR_ROLE_TIERS,
    MODULE_MODELS,
    OPTIONAL_MODULES,
    OpenDecision,
)
from app.schemas.creative_config import STORY_SCALE_LABEL
from app.services import bible_store
from app.services.bible_spec import (
    build_blueprint_schema,
    build_expansion_schema,
    incremental_model,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.platform_rules import platform_name, platform_pacing_guide
from app.services.prompt_format import render_block

logger = logging.getLogger("noveldirector.bible_pipeline")

__all__ = [
    "BibleContext",
    "WAVE_MODULES",
    "build_context",
    "expand_bible",
    "generate_bible",
    "run_blueprint",
    "run_expansion_waves",
]

WAVE_MODULES: dict[str, tuple[str, ...]] = {
    "wave1": ("worlds", "rules", "power_systems"),
    "wave2a": ("characters", "relationships"),
    "wave2b": ("factions", "locations", "items"),
    "wave2c": ("mysteries",),
}

#: Wave 2 的三路并发组；Wave 1 是它们共同的前置。
WAVE2_GROUPS: tuple[str, ...] = ("wave2a", "wave2b", "wave2c")

#: 日志标题用的任务名；与 WAVE_SYSTEM 的人设一一对应。
WAVE_TASK_NAMES: dict[str, str] = {
    "wave1": "扩写世界规则与能力体系",
    "wave2a": "扩写人物塑造与台词声线",
    "wave2b": "扩写舞台场景与道具",
    "wave2c": "扩写悬念与信息边界",
}


@dataclass
class BibleContext:
    kernel: dict[str, Any] = field(default_factory=dict)
    platform_id: str | None = None
    volume_tier: str | None = None
    target_total_words: int | None = None
    target_chapter_words: int | None = None
    genre_primary: str = ""
    user_supplement: str = ""
    constraints: str = ""
    genesis: dict[str, Any] | None = None
    opening_conditions: dict[str, Any] | None = None

    @property
    def platform_line(self) -> str:
        return platform_name(self.platform_id) or "（未指定）"

    @property
    def pacing_line(self) -> str:
        return platform_pacing_guide(self.platform_id) or "无特别节奏要求"

    @property
    def scale_line(self) -> str:
        label = STORY_SCALE_LABEL.get(self.volume_tier or "", self.volume_tier or "（未指定）")
        parts: list[str] = []
        if self.target_total_words:
            parts.append(f"预计总字数约 {max(1, int(self.target_total_words) // 10000)} 万字")
        if self.target_chapter_words:
            parts.append(f"单章约 {int(self.target_chapter_words)} 字")
        return f"{label}（{'，'.join(parts) or '未指定'}）"

    @property
    def premise(self) -> str:
        identity = self.kernel.get("story_identity") if isinstance(self.kernel, dict) else None
        if isinstance(identity, dict):
            for key in ("one_liner", "premise", "logline", "core_premise"):
                value = identity.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return ""

    @property
    def tone_and_genre(self) -> str:
        identity = self.kernel.get("story_identity") if isinstance(self.kernel, dict) else None
        parts: list[str] = []
        if self.genre_primary:
            parts.append(self.genre_primary)
        if isinstance(identity, dict):
            tone = identity.get("narrative_tone")
            if isinstance(tone, str) and tone.strip():
                parts.append(tone.strip())
            genres = identity.get("secondary_genres")
            if isinstance(genres, list) and genres:
                parts.append("、".join(str(g) for g in genres if g))
        return "｜".join(parts) or "（未指定）"

    @property
    def initial_state_block(self) -> str:
        """若已锁定开局锚点与 Genesis 初始状态，格式化为扩写阶段的强约束上下文。"""
        sections: list[str] = []
        if isinstance(self.opening_conditions, dict) and self.opening_conditions:
            # 别直接读 `opening_anchor.label`：库里存的是提案形态
            # （`anchor_options` + `is_recommended`），那个键根本不存在，于是提示词
            # 里会出现「已锁定开局锚点：（）」——模型拿到一个空锚点，等于没有约束。
            from app.services.opening_conditions import resolve_anchor

            anchor = resolve_anchor(self.opening_conditions)
            parts: list[str] = []

            def _bullets(items: list[str]) -> str:
                # `render_block` 给列表加的是顶格 `- `，直接拼在「已发生事件：」后面
                # 会变成「：- M1：…」，而且多行没有缩进。这里手动缩进两级。
                return "\n".join(f"  - {item}" for item in items)

            if anchor.get("label"):
                # 标签本身常带冒号（「危机爆发：…」），用引号括起来才不会读成两层冒号。
                line = f"- 已锁定开局锚点：「{anchor['label']}」"
                if anchor.get("preview"):
                    line += f"（{anchor['preview']}）"
                parts.append(line)
            if anchor.get("occurred"):
                parts.append("- 开局前已发生事件：\n" + _bullets(anchor["occurred"]))
            if anchor.get("excluded"):
                parts.append(
                    "- 开局时尚未发生事件（严禁在圣经静态设定或常识基线中剧透/提前写入）：\n"
                    + _bullets(anchor["excluded"])
                )
            if parts:
                sections.append("### 开局时间锚点与事件边界\n" + "\n".join(parts))

        if isinstance(self.genesis, dict) and self.genesis:
            snapshot = {
                k: self.genesis.get(k)
                for k in (
                    "starting_location",
                    "world_conditions",
                    "character_states",
                    "relationship_states",
                    "inventory_states",
                    "knowledge_states",
                    "active_pressures",
                )
                if self.genesis.get(k)
            }
            if snapshot:
                sections.append(
                    "### 已确认的初始世界状态快照（Genesis t=0）\n"
                    + render_block(snapshot)
                )

        if not sections:
            return ""
        return (
            "## 已确认的开局锚点与初始状态（扩写必须与之严密自洽，严禁把未发生事件写进静态设定或常识基线）\n"
            + "\n\n".join(sections)
        )


async def build_context(
    session: AsyncSession | None,
    project_id: str | None = None,
    *,
    kernel: dict[str, Any] | None = None,
    genre_primary: str = "",
    user_supplement: str = "",
    constraints: str = "",
    genesis: dict[str, Any] | None = None,
    opening_conditions: dict[str, Any] | None = None,
) -> BibleContext:
    ctx = BibleContext(
        kernel=kernel or {},
        genre_primary=genre_primary,
        user_supplement=user_supplement,
        constraints=constraints,
        genesis=genesis,
        opening_conditions=opening_conditions,
    )
    if session is None or not project_id:
        return ctx
    row = await fetch_one(
        session,
        "SELECT platform_id, story_scale, word_count_target, chapter_word_target, "
        "genre_primary FROM projects WHERE id = :pid",
        pid=project_id,
    )
    row = row or {}
    ctx.platform_id = row.get("platform_id")
    ctx.volume_tier = row.get("story_scale")
    ctx.target_total_words = row.get("word_count_target")
    ctx.target_chapter_words = row.get("chapter_word_target")
    ctx.genre_primary = ctx.genre_primary or str(row.get("genre_primary") or "")

    # 扩写阶段若未显式传入 genesis / opening_conditions，自动从库里加载已确认的初始状态
    if ctx.genesis is None:
        try:
            from app.services import genesis as genesis_service

            stored_genesis = await genesis_service.get_genesis(session, project_id)
            if stored_genesis is not None:
                ctx.genesis = (
                    stored_genesis.model_dump(mode="json")
                    if hasattr(stored_genesis, "model_dump")
                    else stored_genesis
                )
        except Exception:  # noqa: BLE001
            pass

    if ctx.opening_conditions is None:
        try:
            from app.services import opening_conditions as opening_service

            # 用原样读取，不用 `get_opening_conditions(...).document`：那个视图对
            # 提案形态（`anchor_options`）的 `document` 是 None，于是整段开局锚点
            # 会被静默跳过——扩写提示词里既没有锚点也没有事件边界。
            ctx.opening_conditions = await opening_service.get_raw_opening_conditions(
                session, project_id
            )
        except Exception:  # noqa: BLE001
            pass

    return ctx


# ---------------------------------------------------------------------------
# Phase 1：骨架
# ---------------------------------------------------------------------------
BLUEPRINT_SYSTEM = """你是商业网络小说创作系统的核心设定骨架设计师（Bible Blueprint Architect）。

## 任务
根据已确认的 Story Kernel 与创作规格，设计本小说跨阶段稳定的【基础设定骨架（Bible Blueprint）】。
本阶段只构建支撑开篇及第一卷正常运转的最小可用骨架（世界前提、核心规则边界、关键能力机制、核心角色阵容、基础关系、初期场景/势力/道具清单与核心谜题），**不编写**外貌细节、声线口癖、人物过往履历、三层揭示方案或长篇背景百科。

## 核心设计原则
1. 严格静动态分离：
   - 骨架只保存开局前客观成立的稳定身份、规则边界与叙事定位；
   - 严禁将剧情开篇后才会发生的事件结果、动态伤病、临时位置或中后期才获得的物品能力写入骨架。
2. 零占位符与按需启用：
   - 严禁输出“未知/未定/不详/待补充/暂无/...”等占位字符串。
   - 根据题材实际需要决定是否创建 power_systems 或 factions；若作品根本不需要对应模块，可在 not_applicable_modules 中声明并使该模块返回 []，严禁为了填表而强行凑数。
3. 保证开篇可演性与对抗张力：
   - characters：严格包含且仅包含 1 名主角（role_tier='protagonist'）；必须至少包含 1 名在开篇阶段即可直接制造麻烦或对立冲突的具名对手（role_tier='antagonist'，其 baseline_goal 必须与主角诉求形成直接冲突，严禁反派目标与主角完全一致）。
   - 角色档位（role_tier）分两层，但**所有档位都必须写全档案**：
     · 核心档位 protagonist / primary_support / key_partner / antagonist：必须写全 gender、age、public_identity、core_contrast、baseline_goal、narrative_value。
     · 次要档位 recurring_guest / supporting / minor / other：同样必须写全 gender、age、public_identity、core_contrast、baseline_goal、narrative_value。**严禁**只写 name 与 public_identity 就省略其余字段——非重要配角的信息也必须生成，否则下游正文只能现编。
   - 每个核心角色必须具备清晰的 core_contrast（性格反差/记忆点）与 narrative_value（为何必须存在）。
   - 至少安排 1 名次要档位的普通关联人物（role_tier 取 supporting / recurring_guest / minor），让开篇世界有可互动的生活质感。
   - locations：开篇及初期阶段至少规划 3 个具体可感的场景（覆盖起点处境、麻烦/冲突来源、阶段性目标地），地名须具象可交互，严禁只写抽象概念名词。
   - power_systems（若启用）：必须同时写清 benefits_or_uses（主角可主动利用的优势与爽点）与 limitations_and_costs（使用代价或触发限制），严禁写成纯负反馈机制。
   - mysteries：truth_summary 必须给出具备反转张力或深层因果的真实答案（严禁同义反复复述问题）。仅 reveal_stage 为 late 或 climax 时可暂填 null，并必须填写 decision_deadline_chapter。
4. 跨实体引用严谨：
   - 所有实体 ID 在全局内唯一且稳定（如 world_01, rule_01, sys_01, char_protagonist, fac_01, loc_01, item_01, rel_01, mys_01）。
   - relationships 中的 party_a_id / party_b_id、factions 中的 base_location_id 必须严格引用本骨架内已声明的合法 ID。
5. 世界四字段各司其职（严禁互相复制，四段内容必须能回答四个不同问题）：
   - core_premise：这个世界的底层运转逻辑与最核心矛盾，高度概括，不铺陈历史。
   - background：世界的历史成因或故事开始前的状态（灾变/穿越/战争之前发生过什么），写「来路」。
   - setting：故事当前可见的地理与社会表象（城邦、街区、气候、阶层、日常秩序），写「现在长什么样」。
   - summary：面向读者的一句话推介语，像书封文案，用有画面感的一句话概括世界看点。
   四段不得是同一段话的改写或复制；每段控制在 1~3 句，避免写成背景百科。
6. 思考与输出收敛：
   - 内部思考紧扣人物阵营对抗、规则边界与开篇舞台搭建，控制精炼，严禁提前起草完整 JSON。
   - 只输出一个合法 JSON 对象（首字符为 {{，末字符为 }}），不使用 Markdown 代码块或任何解释。除 JSON 键名和枚举值外，全部使用简体中文。

## 输出 JSON Schema
{blueprint_json_schema}
"""

BLUEPRINT_USER = """请根据以下已确认的 Story Kernel 与项目规格，生成本作品的 Bible Blueprint（设定骨架）JSON。

## 已确认的 Story Kernel
{kernel_json}

## 投放平台与体量规格
- 首发平台：{platform_name}（{platform_pacing_guide}）
- 全书体量：{volume_tier}

## 补充设定与硬性约束
- 用户补充设定：{user_supplement}
- 创作硬约束：{constraints}

请直接输出符合 Schema 要求的 Bible Blueprint JSON。"""


def build_blueprint_prompt(ctx: BibleContext) -> str:
    return BLUEPRINT_USER.format(
        kernel_json=render_block(ctx.kernel) if ctx.kernel else "（未提供）",
        platform_name=ctx.platform_line,
        platform_pacing_guide=ctx.pacing_line,
        volume_tier=ctx.scale_line,
        user_supplement=ctx.user_supplement.strip() or "（未提供）",
        constraints=ctx.constraints.strip() or "（未提供）",
    )


def blueprint_system_prompt() -> str:
    schema = build_blueprint_schema()
    return BLUEPRINT_SYSTEM.format(
        blueprint_json_schema=json.dumps(schema, ensure_ascii=False, indent=2)
    )


# ---------------------------------------------------------------------------
# Phase 2：扩写
# ---------------------------------------------------------------------------
_COMMON_EXPANSION_RULES = """1. 绝对忠实骨架：严禁篡改骨架中已锁定的实体 ID、名称、核心前提或边界约束。
2. 增量返回：只输出每个实体用于定位的 ID 字段以及本次要求扩写的新增字段，不要重复输出骨架阶段已存在的字段。
3. 静动态分离：严禁写入开篇后才发生的剧情事件或角色当下状态。
4. 输出规范：只输出一个合法 JSON 对象（首字符为 {{，末字符为 }}），不使用 Markdown 代码块或任何解释。除键名与枚举值外全部使用简体中文，严禁使用“未知/暂无”等占位符。"""

WAVE_SYSTEM: dict[str, str] = {
    "wave1": """你是商业网络小说世界观细节扩写专家。

## 任务
基于已锁定的 Story Kernel 与 Bible Blueprint 骨架，对【世界背景（worlds）】【世界规则（rules）】和【能力体系（power_systems）】进行细节扩写，补齐所有尚未填充的扩写字段。

## 核心规则
""" + _COMMON_EXPANSION_RULES + """
5. 规则可执行化：每条规则的 conditions（生效条件）和 effects（作用结果）必须具体、可判定、可拍出画面，避免空洞抽象描述；没有合理例外时 exceptions 填 []，严禁为了凑数编造例外。
6. 体系引用对齐：power_systems 与 rules 中的 related_rule_ids 必须严格引用骨架中已定义的合法 rule_id。若 power_systems 在骨架中为空或标记为不适用，直接返回 []。

## 输出 JSON Schema
{expansion_json_schema}
""",
    "wave2a": """你是商业网络小说人物塑造与台词声线设计师。

## 任务
基于 Story Kernel、Bible Blueprint 骨架以及已确立的世界规则，对全部核心人物（characters）和实体关系（relationships）进行血肉扩写，补齐外貌、性格、过往经历、初始技能、声线指纹与关系化学反应。

## 核心规则
""" + _COMMON_EXPANSION_RULES + """
5. 强差异化指纹（反同质化）：所有人物同框设计，必须确保各自拥有截然不同的性格缺陷、行为惯性、初始技能与说话风格；严禁把主角的技能、幽默方式或性格标签复制给其他配角。
6. appearance 必须结合人物职业与性格，独立构思 1~2 个让读者一眼记住的鲜明外貌、服饰或习惯性细节锚点。
7. initial_abilities_or_skills 只能填写开局即已具备的合理技能，严禁偷跑中后期才能习得的能力，且必须符合已确立的世界规则。
8. 声线指纹（voice_profile）：仅为主角与主要常驻配角填写完整 voice_profile，其余次要人物填 null；catchphrase 必须是自然贴合性格的日常说话习惯用语，严禁编造假大空的口号式台词，若无明显口头禅则留空字符串；voice_distinction 必须明确指出该人物在用词、句式或情绪表达上与其他主要人物最显著的差异。
9. 关系静态底色：relationships 只扩写开局前长期积淀的情感基础与日常互动化学反应，严禁剧透开篇后才会发生的关系转折事件。

## 输出 JSON Schema
{expansion_json_schema}
""",
    "wave2b": """你是商业网络小说舞台场景与道具设定专家。

## 任务
基于 Story Kernel、Bible Blueprint 骨架以及已确立的世界规则，对势力（factions）、地点（locations）和关键物品（items）进行细节扩写，使其具备极强的画面感、感官细节与规则互动性。

## 核心规则
""" + _COMMON_EXPANSION_RULES + """
5. 场景可拍出（locations）：terrain_and_climate 须写清具体的空间布局与环境氛围；sensory_detail 必须给出一个可直接在正文中复用的具体感官锚点（气味、声响、光线或材质触感）；connected_location_ids 与 related_rule_ids 必须严格引用已有合法 ID。
6. 物品具象化（items）：physical_appearance 必须具体写出材质质感、长期使用或岁月留下的磨损痕迹；abnormal_detail 必须给出至少一个与众不同的异常细节；usage_conditions 与 limitations 须与物品定位及世界规则严密自洽，不写当下由谁持有。
7. 势力可运转（factions）：写清行事准则、声望地位、内部结构及客观局限，不写动态战损或临时控制状态。若 factions 在骨架中为 []，返回 [] 即可。

## 输出 JSON Schema
{expansion_json_schema}
""",
    "wave2c": """你是商业网络小说悬念与信息边界架构师。

## 任务
基于 Story Kernel、Bible Blueprint 骨架及已确立的世界规则与人物，为每个核心谜题（mysteries）设计三层揭示路径与严格禁透清单，并提炼开局前世界大众或相关方已知的常识基线（common_knowledge_baseline），同时整理留待后期再定的 open_decisions。

## 核心规则
""" + _COMMON_EXPANSION_RULES + """
5. 三层揭示结构（reveal_plan）：每个谜题必须严格按照【layer_01 表象（先看到的假象或局部事实）→ layer_02 机制（背后的真实运转因果）→ layer_03 代价（揭开或触碰真相后必须承担的后果）】三层递进编写。
6. 防剧透边界（must_hide_until_reveal）：必须明确列出在对应 reveal_stage 到达之前，对未破局角色和读者必须严格隐瞒的具体线索或核心事实，不得为空数组。
7. 严格隔离“常识”与“秘密”：common_knowledge_baseline 只写故事正式开局前，一般民众或业内人士理应知晓的客观常识（3~6 条）；严禁把主角的特殊能力机制、尚未揭晓的谜题真相、以及开局后才会发生的事件写入常识基线。
8. 未定决策梳理（open_decisions）：仅保留真正需要留待后续卷册扩写或作者后续拍板的设定决策（无则 []，严禁凑数）。

## 输出 JSON Schema
{expansion_json_schema}
""",
}

#: Wave 2C 在实体之外还要产出的表级字段。
WAVE2C_TABLE_FIELDS = {
    "common_knowledge_baseline": {
        "type": "array",
        "items": {"type": "string"},
        "description": "故事开局前相关方普遍知晓的客观常识（3~6 条）",
    },
    "open_decisions": {
        "type": "array",
        "items": OpenDecision.model_json_schema(ref_template="#/$defs/{model}"),
        "description": "留待后续卷册或作者拍板的设定决策",
    },
}


def _wave_schema(wave: str) -> dict[str, Any]:
    modules = list(WAVE_MODULES[wave])
    schema = build_expansion_schema(modules)
    if wave == "wave2c":
        for key, spec in WAVE2C_TABLE_FIELDS.items():
            schema["properties"][key] = spec
            if key not in schema["required"]:
                schema["required"].append(key)
        defs = schema.setdefault("$defs", {})
        for name, value in (OpenDecision.model_json_schema(ref_template="#/$defs/{model}").get("$defs") or {}).items():
            defs.setdefault(name, value)
    return schema


def wave_system_prompt(wave: str) -> str:
    schema = _wave_schema(wave)
    return WAVE_SYSTEM[wave].format(
        expansion_json_schema=json.dumps(schema, ensure_ascii=False, indent=2)
    )


def _wave_user_prompt(
    wave: str, ctx: BibleContext, bible: bible_store.BibleAggregate, wave1: dict[str, Any]
) -> str:
    def block(modules: Iterable[str]) -> str:
        payload = {m: [e.model_dump(mode="json", exclude={"field_sources"}) for e in bible.module(m)] for m in modules}
        return render_block(payload) if any(payload.values()) else "（空）"

    init_block = ctx.initial_state_block
    init_section = f"\n\n{init_block}" if init_block else ""

    if wave == "wave1":
        return f"""请对以下已锁定的世界、规则与能力骨架进行细节扩写。

## 故事核心摘要与基调
- 题材与基调：{ctx.tone_and_genre}
- 故事前提：{ctx.premise or '（未提供）'}
- 创作禁忌：{ctx.constraints or '（未提供）'}{init_section}

## 已锁定的 Bible Blueprint（世界、规则与能力骨架）
{block(('worlds', 'rules', 'power_systems'))}

请直接输出增量扩写 JSON。"""

    if wave == "wave2a":
        return f"""请对以下已锁定的人物与关系骨架进行细节扩写。

## 叙事基调与人物塑造约束
- 叙事基调：{ctx.tone_and_genre}
- 创作禁忌：{ctx.constraints or '（未提供）'}{init_section}

## 已确立的世界与规则摘要（人物能力与经历必须符合以下基准）
{render_block(wave1) if wave1 else '（尚未扩写）'}

## 已锁定的角色与关系骨架
{block(('characters', 'relationships'))}

## 可关联的其他实体索引（地点/势力/物品，仅供参考背景）
{block(('factions', 'locations', 'items'))}

请直接输出增量扩写 JSON。"""

    if wave == "wave2b":
        return f"""请对以下已锁定的势力、地点与关键物品骨架进行细节扩写。

## 故事基调与核心冲突
- 题材与基调：{ctx.tone_and_genre}
- 核心冲突：{ctx.premise or '（未提供）'}{init_section}

## 已确立的世界与规则摘要
{render_block(wave1) if wave1 else '（尚未扩写）'}

## 已锁定的势力、地点与道具骨架
{block(('factions', 'locations', 'items'))}

## 人物骨架索引（仅用于对齐风俗与背景归属，不写动态持有）
{block(('characters',))}

请直接输出增量扩写 JSON。"""

    return f"""请对以下已锁定的核心谜题骨架进行揭示路径扩写，并生成开局常识基线。

## 故事核心与边界
- 故事前提：{ctx.premise or '（未提供）'}
- 创作边界：{ctx.constraints or '（未提供）'}{init_section}

## 已确立的世界、规则与人物骨架摘要
- 世界与规则：
{render_block(wave1) if wave1 else '（尚未扩写）'}
- 核心人物：
{block(('characters',))}

## 已锁定的谜题骨架
{block(('mysteries',))}

请直接输出增量扩写 JSON。"""


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def _payload(res: GatewayResponse | None) -> dict[str, Any]:
    if res is None:
        return {}
    data = res.parsed_json
    if isinstance(data, list):
        data = next((item for item in data if isinstance(item, dict)), None)
    if not isinstance(data, dict):
        return {}
    nested = data.get("content")
    if isinstance(nested, str) and nested.strip().startswith("{"):
        try:
            inner = json.loads(nested)
        except ValueError:
            inner = None
        if isinstance(inner, dict):
            return inner
    return data


def _entities(module: str, raw: Any, *, incremental: bool = False) -> list[Any]:
    """把模型给的一组条目收敛成模型对象；坏条目跳过而不是整份失败。

    `incremental=True`（Phase 2 扩写）：用增量模型校验——只要求 ID，出现的字段
    仍做完整类型/枚举/嵌套校验，骨架字段不要求（由骨架行提供）。
    `incremental=False`（Phase 1 骨架）：用全量模型校验。
    """
    model = incremental_model(module) if incremental else MODULE_MODELS[module]
    out: list[Any] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        payload = {k: v for k, v in item.items() if k != "field_sources"}
        try:
            out.append(model.model_validate(payload))
        except Exception as exc:  # noqa: BLE001
            logger.info("bible_pipeline: 跳过无法解析的 %s 条目：%s", module, exc)
    return out


async def _ask(
    *,
    node: str,
    task: str,
    system: str,
    user: str,
    session: AsyncSession | None,
    user_id: str | None,
    temperature: float,
    max_tokens: int,
    prompt_version: str,
    no_think: bool = False,
) -> GatewayResponse | None:
    try:
        return await model_gateway.chat_completion(
            node=node,
            task_name=task,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            session=session,
            user_id=user_id,
            prompt_template="onboarding_bible",
            prompt_version=prompt_version,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            no_think=no_think,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("bible_pipeline: %s 调用失败：%s", task, exc)
        return None


# ---------------------------------------------------------------------------
# 阶段执行
# ---------------------------------------------------------------------------
async def run_blueprint(
    session: AsyncSession | None,
    bible_id: str,
    ctx: BibleContext,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Phase 1：生成骨架并落库。返回 `{problems, not_applicable_modules}`。"""
    res = await _ask(
        node="bible_blueprint",
        task="生成世界设定骨架 (Bible Blueprint)",
        system=blueprint_system_prompt(),
        user=build_blueprint_prompt(ctx),
        session=session,
        user_id=user_id,
        temperature=0.5,
        max_tokens=8192,
        prompt_version="v6-blueprint",
    )
    payload = _payload(res)
    problems: list[str] = []
    if not payload:
        problems.append("骨架阶段没有返回可解析的 JSON")
        await bible_store.set_module_status(
            session, bible_id, {module: "failed" for module in BIBLE_MODULES}
        )
        return {"problems": problems, "not_applicable_modules": []}

    not_applicable = [
        str(item) for item in (payload.get("not_applicable_modules") or [])
        if isinstance(item, str)
    ]

    for module in BIBLE_MODULES:
        if module in not_applicable:
            await bible_store.replace_module(session, bible_id, module, [], status="not_applicable")
            continue
        entities = _entities(module, payload.get(module))
        if not entities:
            # 可空模块回 `[]` 是「这本书没有」的答案，不是失败：标成 failed 会让
            # 整份 Bible 永远停在 blueprint_ready，作者反复点重试也补不出东西。
            if module in OPTIONAL_MODULES and module in payload:
                await bible_store.replace_module(
                    session, bible_id, module, [], status="not_applicable"
                )
                continue
            problems.append(f"骨架缺少模块 {module}")
            await bible_store.set_module_status(session, bible_id, {module: "failed"})
            continue
        await bible_store.replace_module(session, bible_id, module, entities, status="blueprint")

    open_decisions = [
        d if isinstance(d, dict) else d.model_dump(mode="json")
        for d in (payload.get("open_decisions") or [])
    ]
    await bible_store.set_table_fields(session, bible_id, open_decisions=open_decisions)

    # 类目级自检：主角唯一、有具名对手、有普通人、地点够数。
    problems.extend(_skeleton_problems(payload, not_applicable))
    return {"problems": problems, "not_applicable_modules": not_applicable}


def _skeleton_problems(payload: dict[str, Any], not_applicable: list[str]) -> list[str]:
    problems: list[str] = []
    worlds = [w for w in (payload.get("worlds") or []) if isinstance(w, dict)]
    if worlds:
        # 四个字段各写一件事。模型很容易把一句核心前提复制成四段，页面上
        # 看起来「写了很多」，实际没有任何历史成因、当前表象或推介语。
        labels = {
            "core_premise": "核心前提",
            "background": "世界背景（历史成因）",
            "setting": "当前世界表象（地理与社会）",
            "summary": "一句话推介",
        }
        missing = [
            label for key, label in labels.items()
            if not str(worlds[0].get(key) or "").strip()
        ]
        if missing:
            problems.append(f"世界设定缺少 {', '.join(missing)}")
        values = {
            label: str(worlds[0].get(key) or "").strip()
            for key, label in labels.items()
            if str(worlds[0].get(key) or "").strip()
        }
        # 只抓「四段全一样」还不够：模型常把 background 复制成 setting，或者
        # 拿 core_premise 顶掉 summary，剩下两段是真的——页面看起来像写了四段，
        # 实际有两段是回声。任意两段完全相同都算复制。
        duplicated = sorted(
            {
                " / ".join(sorted((a, b)))
                for a, b in itertools.combinations(values, 2)
                if values[a] == values[b]
            }
        )
        if duplicated:
            problems.append(
                "世界的四段文案不能互相复制，以下字段内容相同：" + "；".join(duplicated)
            )
    chars = [c for c in (payload.get("characters") or []) if isinstance(c, dict)]
    if chars:
        if len([c for c in chars if c.get("role_tier") == "protagonist"]) != 1:
            problems.append("骨架必须包含且仅包含 1 名主角（role_tier='protagonist'）")
        if not any(c.get("role_tier") == "antagonist" for c in chars):
            problems.append("骨架缺少 role_tier='antagonist' 的具名对手")
        # `other` 是兜底档位，说明模型自己也没想清楚这人算什么，不计入「生活质感」。
        if not any(c.get("role_tier") in (MINOR_ROLE_TIERS - {"other"}) for c in chars):
            problems.append("骨架缺少 role_tier='supporting' 的普通关联人物")
        # 所有档位都要求完整档案；缺字段是问题，不能当成正常答案。
        for c in chars:
            missing = [f for f in CORE_PROFILE_FIELDS if not str(c.get(f) or "").strip()]
            if missing:
                name = c.get("name") or c.get("character_id")
                problems.append(f"角色「{name}」缺少 {', '.join(missing)}")
    if "locations" not in not_applicable:
        locs = [l for l in (payload.get("locations") or []) if isinstance(l, dict)]
        if len(locs) < 3:
            problems.append(f"骨架只有 {len(locs)} 个地点，开篇至少需要 3 个")
    return problems


def _empty_answer_status(module: str) -> str | None:
    """模型明确回了 `[]` 时，这个模块算什么状态？

    可空模块（势力 / 关系 / 道具 / 能力体系）回 `[]` 是**答案**：这本书就是没有。
    不标 `not_applicable` 的话，它永远停在 `blueprint`，`lifecycle_status` 也就
    永远升不到 `expanded`——作者会以为扩写一直没跑完，反复点重试。
    必填模块回 `[]` 只说明这一路没写出来，保持原状，留给重试。
    """
    return "not_applicable" if module in OPTIONAL_MODULES else None


def normalize_waves(waves: Iterable[str] | None) -> tuple[str, ...]:
    """把调用方给的波次收敛成合法子集；空 = 全部。

    单独重试一波是方案的硬要求：某一路偶发格式错就整份重生成，等于把已经
    扩写好的模块再赌一次。这里只做校验，不替调用方猜。
    """
    if not waves:
        return ("wave1", *WAVE2_GROUPS)
    wanted = [str(w).strip().lower() for w in waves if str(w).strip()]
    unknown = [w for w in wanted if w not in WAVE_MODULES]
    if unknown:
        raise ValueError(f"未知的扩写波次：{'、'.join(unknown)}")
    # 保持固定顺序：Wave 1 必须先于三路并发，2A→2B→2C 只为落库确定性。
    return tuple(w for w in ("wave1", *WAVE2_GROUPS) if w in wanted)


def wave1_context(bible: bible_store.BibleAggregate) -> dict[str, Any]:
    """已落库的 Wave 1 结果，作为 Wave 2 的上下文。

    单独重试 2A/2B/2C 时不会重跑 Wave 1，所以这份摘要得从库里取，而不是
    从本次响应里取——否则重试那一波看到的是「世界尚未扩写」。
    """
    return {
        module: [
            entity.model_dump(mode="json", exclude={"field_sources"})
            for entity in bible.module(module)
        ]
        for module in WAVE_MODULES["wave1"]
    }


async def run_expansion_waves(
    session: AsyncSession | None,
    bible_id: str,
    ctx: BibleContext,
    *,
    user_id: str | None = None,
    waves: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Phase 2：Wave 1 串行 → Wave 2A/2B/2C 并发；落库串行。

    `waves` 为空表示全跑；给定子集时只跑那几波（单独重试用）。
    """
    selected = normalize_waves(waves)
    bible = await bible_store.get_bible_by_id(session, bible_id)
    if bible is None:
        raise ValueError(f"bible {bible_id} 不存在")

    problems: list[str] = []
    ran: list[str] = []

    # --- Wave 1（串行）---
    wave1_summary: dict[str, Any] = {}
    if "wave1" in selected:
        wave1_res = await _ask(
            node="bible_expand_wave1",
            task=WAVE_TASK_NAMES["wave1"],
            system=wave_system_prompt("wave1"),
            user=_wave_user_prompt("wave1", ctx, bible, {}),
            session=session,
            user_id=user_id,
            temperature=0.55,
            max_tokens=12000,
            prompt_version="v6-wave1",
            no_think=True,
        )
        wave1_payload = _payload(wave1_res)
        if not wave1_payload:
            problems.append("Wave 1 没有返回可解析的 JSON")
            await bible_store.set_module_status(
                session, bible_id, {m: "failed" for m in WAVE_MODULES["wave1"]}
            )
        else:
            empty: dict[str, str] = {}
            for module in WAVE_MODULES["wave1"]:
                entities = _entities(module, wave1_payload.get(module), incremental=True)
                if entities:
                    await bible_store.upsert_entities(session, bible_id, module, entities)
                elif module in wave1_payload:
                    status = _empty_answer_status(module)
                    if status:
                        empty[module] = status
            if empty:
                await bible_store.set_module_status(session, bible_id, empty)
            ran.append("wave1")

    # --- Wave 2A / 2B / 2C（并发模型调用）---
    pending = [wave for wave in WAVE2_GROUPS if wave in selected]
    if pending:
        bible = await bible_store.get_bible_by_id(session, bible_id) or bible
        wave1_summary = wave1_context(bible)
        tasks = {
            wave: _ask(
                node=f"bible_expand_{wave}",
                task=WAVE_TASK_NAMES[wave],
                system=wave_system_prompt(wave),
                user=_wave_user_prompt(wave, ctx, bible, wave1_summary),
                session=session,
                user_id=user_id,
                temperature=0.55,
                max_tokens=12000,
                prompt_version=f"v6-{wave}",
                no_think=True,
            )
            for wave in pending
        }
        results = dict(
            zip(tasks.keys(), await asyncio.gather(*tasks.values(), return_exceptions=True))
        )

        for wave, result in results.items():
            if isinstance(result, Exception) or result is None:
                problems.append(f"{wave} 调用失败")
                await bible_store.set_module_status(
                    session, bible_id, {m: "failed" for m in WAVE_MODULES[wave]}
                )
                continue
            payload = _payload(result)
            if not payload:
                problems.append(f"{wave} 没有返回可解析的 JSON")
                await bible_store.set_module_status(
                    session, bible_id, {m: "failed" for m in WAVE_MODULES[wave]}
                )
                continue
            empty: dict[str, str] = {}
            for module in WAVE_MODULES[wave]:
                entities = _entities(module, payload.get(module), incremental=True)
                if entities:
                    await bible_store.upsert_entities(session, bible_id, module, entities)
                elif module in payload:
                    status = _empty_answer_status(module)
                    if status:
                        empty[module] = status
            if empty:
                await bible_store.set_module_status(session, bible_id, empty)
            if wave == "wave2c":
                ckb = [
                    str(x) for x in (payload.get("common_knowledge_baseline") or [])
                    if str(x).strip()
                ]
                decisions = [
                    d if isinstance(d, dict) else d.model_dump(mode="json")
                    for d in (payload.get("open_decisions") or [])
                ]
                await bible_store.set_table_fields(
                    session,
                    bible_id,
                    common_knowledge_baseline=ckb or None,
                    open_decisions=decisions or None,
                )
            ran.append(wave)

    return {"problems": problems, "waves": ran}


async def generate_bible(
    session: AsyncSession | None,
    project_id: str,
    ctx: BibleContext,
    *,
    user_id: str | None = None,
    source: str = "ai_inferred",
    blueprint_only: bool = False,
) -> tuple[bible_store.BibleAggregate, list[str]]:
    """跑完骨架阶段，并按需决定是否立即执行分波扩写。"""
    bible = await bible_store.create_bible(
        session,
        project_id,
        source=source,
        change_reason="仅生成骨架 (Blueprint)" if blueprint_only else "两阶段生成：骨架 + 分波扩写",
        user_id=user_id,
    )
    blueprint = await run_blueprint(session, bible.id, ctx, user_id=user_id)
    if blueprint_only:
        latest = await bible_store.get_bible_by_id(session, bible.id)
        await _settle_lifecycle(session, bible.id, latest)
        problems = list(blueprint["problems"])
        if problems:
            logger.info("bible_pipeline: 骨架生成完成但有 %s 处问题：%s", len(problems), problems[:5])
        return await bible_store.get_bible_by_id(session, bible.id), problems  # type: ignore[return-value]

    expansion = await run_expansion_waves(session, bible.id, ctx, user_id=user_id)

    latest = await bible_store.get_bible_by_id(session, bible.id)
    await _settle_lifecycle(session, bible.id, latest)
    problems = [*blueprint["problems"], *expansion["problems"]]
    if problems:
        logger.info("bible_pipeline: 生成完成但有 %s 处问题：%s", len(problems), problems[:5])
    return await bible_store.get_bible_by_id(session, bible.id), problems  # type: ignore[return-value]


async def _settle_lifecycle(
    session: AsyncSession, bible_id: str, bible: bible_store.BibleAggregate | None
) -> str:
    """按模块状态定生命周期：全部有内容才是 expanded，否则停在 blueprint_ready。

    `blueprint_ready` 不是失败态，而是「骨架可用、细节还没补齐」——作者可以先
    读骨架，再点某一路重试，不必整份重生成。
    """
    statuses = dict(bible.module_status) if bible else {}
    failed = [m for m, s in statuses.items() if s == "failed"]
    pending = [m for m, s in statuses.items() if s in ("pending", "blueprint")]
    if statuses:
        status = "blueprint_ready" if (failed or pending) else "expanded"
    else:
        # 没有模块状态（旧行、外部写入）时按内容判：内容不会撒谎。
        from app.services.bible_spec import PHASE_EXPANSION, phase_of_aggregate

        status = (
            "expanded"
            if phase_of_aggregate(bible) == PHASE_EXPANSION
            else "blueprint_ready"
        )
    await session.execute(
        text("UPDATE bibles SET lifecycle_status = :s, updated_at = now() WHERE id = :bid"),
        {"s": status, "bid": bible_id},
    )
    return status


async def expand_bible(
    session: AsyncSession,
    project_id: str,
    ctx: BibleContext,
    *,
    waves: Iterable[str] | None = None,
    user_id: str | None = None,
) -> tuple[bible_store.BibleAggregate, dict[str, Any]]:
    """在**已有骨架**上补扩写（可只跑某几波）。

    单独重试的前提是骨架还在：拿不到工作版本、或骨架阶段就没成功，直接说清楚，
    不要在这里悄悄新建一版——那会让作者以为「重试」把已确认的内容冲掉了。
    """
    from app.core.errors import Conflict, NotFound

    bible = await bible_store.get_working_bible(session, project_id)
    if bible is None:
        raise NotFound("还没有 Bible 骨架，无法扩写", details={"project_id": project_id})
    if bible.lifecycle_status == "confirmed":
        raise Conflict("当前 Bible 已确认，扩写请先复制一版草稿")
    # 骨架阶段整体失败时（每个模块都还是 pending/failed），扩写只会让 Wave 2
    # 对着一片空白编细节——那不是重试，那是重新生成。直接说清楚。
    if not set(bible.module_status.values()) & {"blueprint", "expanded", "not_applicable"}:
        raise Conflict(
            "骨架还没生成成功，扩写无从下手。请先重新生成设定集（会重建骨架）",
            details={"module_status": dict(bible.module_status)},
        )

    result = await run_expansion_waves(
        session, bible.id, ctx, user_id=user_id, waves=waves
    )
    latest = await bible_store.get_bible_by_id(session, bible.id)
    status = await _settle_lifecycle(session, bible.id, latest)
    return (
        await bible_store.get_bible_by_id(session, bible.id) or bible,
        {**result, "lifecycle_status": status},
    )
