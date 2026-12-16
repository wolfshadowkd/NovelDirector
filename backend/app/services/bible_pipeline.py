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
from typing import Any, Callable, Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one
from app.schemas.bible_v3 import (
    BIBLE_MODULES,
    CORE_PROFILE_FIELDS,
    MINIMAL_PROFILE_FIELDS,
    MINOR_ROLE_TIERS,
    MODULE_ID_FIELD,
    MODULE_MODELS,
    OPTIONAL_MODULES,
    OpenDecision,
    is_core_role,
)
from app.schemas.creative_config import STORY_SCALE_LABEL
from app.services import bible_store
from app.services.bible_ids import (
    ID_CONVENTION_RULE,
    canonicalize_pack,
    canonicalize_wave,
)
from app.services.bible_spec import (
    build_blueprint_schema,
    build_expansion_schema,
    incremental_model,
    module_status_of,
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
    "generate_opening_pack",
    "run_blueprint",
    "run_expansion_waves",
]

WAVE_MODULES: dict[str, tuple[str, ...]] = {
    "wave1": ("worlds", "rules", "power_systems"),
    "wave2a": ("characters", "relationships"),
    "wave2b": ("factions", "locations", "items"),
    "wave2c": ("mysteries",),
}

#: 扩写波次可以顺带新增的实体区块。
#:
#: **只留 wave1。** 角色 / 关系 / 地点 / 道具 / 势力 / 谜题的新增一律不在这里做，
#: 原因有两条，都是实测出来的：
#:
#: 1. 扩写跑在**排卡之前**，而 `build_context()` 里只有 kernel / genesis /
#:    opening_conditions——没有章节规划、没有"这一章要干什么"。模型是在完全
#:    不知道本章剧情的前提下按"t=0 的世界还应该有什么"去补，属于提前铺货。
#:    实测一次开章，wave2b 凭空造了 3 个地点、2 个道具、1 个势力，本章一个都
#:    没用到，白花两分钟。
#: 2. 开局状态（Genesis / 骨架）已经把这一章要用的舞台定义清楚了。真正需要
#:    新实体的时刻是**蓝图点名**与**正文即兴**，两者都在排卡之后；定稿时由
#:    `ChapterStateCommitter` 的 `emergent_named_entities` 回流建档。
#:
#: wave1 保留创建：规则与力量体系是全书复用的，不像"这一章用不到的地点"那样
#: 是纯浪费，而且蓝图写 `cost_principles`、要素的 `trigger` 时需要它们的具体边界。
WAVE_CREATION_BLOCKS: dict[str, dict[str, str]] = {
    "wave1": {"new_rules": "rules", "new_power_systems": "power_systems"},
}

#: 新增实体的落库顺序：被引用者先写，引用者后写。
_NEW_ENTITY_ORDER: tuple[str, ...] = (
    "rules", "power_systems", "characters", "locations", "items", "factions",
    "relationships", "mysteries",
)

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
    seed_idea: str = ""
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
        """已锁定开局镜头与 Genesis 初始状态的强约束上下文（扩写阶段用）。"""
        sections: list[str] = []
        if isinstance(self.opening_conditions, dict) and self.opening_conditions:
            from app.services.opening_conditions import render_opening_shot, resolve_opening_option

            shot = resolve_opening_option(self.opening_conditions)
            if shot:
                sections.append("### 已选定的开局镜头（t=0 唯一事实来源）\n" + render_opening_shot(shot))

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
            "## 已确认的开局与初始状态（扩写必须与之严密自洽；卡外的人、物、信息视为尚未发生）\n"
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
    seed_idea: str = "",
    genesis: dict[str, Any] | None = None,
    opening_conditions: dict[str, Any] | None = None,
) -> BibleContext:
    ctx = BibleContext(
        kernel=kernel or {},
        genre_primary=genre_primary,
        user_supplement=user_supplement,
        constraints=constraints,
        seed_idea=seed_idea,
        genesis=genesis,
        opening_conditions=opening_conditions,
    )
    if session is None or not project_id:
        return ctx
    row = await fetch_one(
        session,
        "SELECT platform_id, story_scale, word_count_target, chapter_word_target, "
        "genre_primary, seed_idea FROM projects WHERE id = :pid",
        pid=project_id,
    )
    row = row or {}
    ctx.platform_id = row.get("platform_id")
    ctx.volume_tier = row.get("story_scale")
    ctx.target_total_words = row.get("word_count_target")
    ctx.target_chapter_words = row.get("chapter_word_target")
    ctx.genre_primary = ctx.genre_primary or str(row.get("genre_primary") or "")
    ctx.seed_idea = ctx.seed_idea or str(row.get("seed_idea") or "")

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

            # 用原样读取，不用 `get_opening_conditions(...).chosen`：扩写提示词要的是
            # 完整选择（含 `manual_opening`），由 `resolve_opening_option` 统一取卡。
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
   - 严禁输出“未知/未定/待补充/暂无/...”等占位字符串。
   - 唯一例外：核心档位的 age 若角色本无年龄概念（怪物 / 机械 / 灵体 / 异界投影等），
     必须写「不详（原因）」（如「不详（异界意志投影，无年龄概念）」），**不得留空**——
     留空会被闸门判为数据缺失而拦截；其他字段不适用这个例外。
   - 根据题材实际需要决定是否创建 power_systems 或 factions；若作品根本不需要对应模块，可在 not_applicable_modules 中声明并使该模块返回 []，严禁为了填表而强行凑数。
3. 保证开篇可演性与对抗张力：
   - characters：严格包含且仅包含 1 名主角（role_tier='protagonist'）；必须至少包含 1 名在开篇阶段即可直接制造麻烦或对立冲突的具名对手（role_tier='antagonist'，其 baseline_goal 必须与主角诉求形成直接冲突，严禁反派目标与主角完全一致）。
   - 命名：Kernel 不负责起名，角色与地名由你在这份骨架里首次确定；若 Kernel 或作者创意里已经写出某个人名/地名，沿用原文，不要另起一个。
   - 角色档位（role_tier）分两层，档案完整度不同：
     · 核心档位 protagonist / primary_support / key_partner / antagonist：必须写全 gender、age、public_identity、core_contrast、baseline_goal、narrative_value。这些角色贯穿全书，档案缺失下游正文只能现编身份。age 若角色本无年龄概念（怪物 / 机械 / 灵体 / 异界投影等），写「不详（原因）」，不得留空。
     · 次要档位 recurring_guest / supporting / minor / other：必须写全 name、gender、public_identity、narrative_value（为何必须存在：他在这一场承担什么具体功能）；age / core_contrast / baseline_goal 等其余字段留空是**正常答案**，不要为了填表编造。真正会反复出场、与主角持续对抗或合作的人应定为核心档位，不要用 supporting 兜底。
   - 每个核心角色必须具备清晰的 core_contrast（性格反差/记忆点）与 narrative_value（为何必须存在）。
   - 至少安排 1 名次要档位的普通关联人物（role_tier 取 supporting / recurring_guest / minor），让开篇世界有可互动的生活质感。
   - locations：开篇及初期阶段至少规划 3 个具体可感的场景（覆盖起点处境、麻烦/冲突来源、阶段性目标地），地名须具象可交互，严禁只写抽象概念名词。
   - power_systems（若启用）：必须同时写清 benefits_or_uses（主角可主动利用的优势与爽点）与 limitations_and_costs（使用代价或触发限制），严禁写成纯负反馈机制。
   - mysteries：truth_summary 必须给出具备反转张力或深层因果的真实答案（严禁同义反复复述问题）。仅 reveal_stage 为 late 或 climax 时可暂填 null，并必须填写 decision_deadline_chapter。
4. 跨实体引用严谨：
   - 所有实体 ID 在全局内唯一且稳定。{id_convention}
   - 前缀之后的部分用名称拼音或英文短语（如 char_<人物名拼音>、loc_<地点名拼音>），不要用 char_01 这种序号——序号在重写时会错位到别人身上。
   - relationships 中的 party_a_id / party_b_id、factions 中的 base_location_id 必须严格引用本骨架内已声明的合法 ID。
5. 世界四字段各司其职（严禁互相复制，四段内容必须能回答四个不同问题）：
   - core_premise：这个世界的底层运转逻辑与最核心矛盾，高度概括，不铺陈历史。
   - background：世界的历史成因或故事开始前的状态（世界如何形成、此前发生过什么重大变故），写「来路」。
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
        blueprint_json_schema=json.dumps(schema, ensure_ascii=False, indent=2),
        id_convention=ID_CONVENTION_RULE,
    )


# ---------------------------------------------------------------------------
# 开局包：一次调用同时生成「最小 Bible 骨架 + Genesis」
# ---------------------------------------------------------------------------
#
# 旧流程是两次调用：先立骨架（定人名/地点），再照骨架推 t=0。实测两次合计约
# 170s，其中大头是思考 token；而骨架里真正被 Genesis 消费的只有「在场的人」
# 和「开局地点」。所以开局这一步改成一次调用、只写最小骨架：
#
# * characters 只放 t=0 在场阵容（主角 + 镜头里的配角）；
# * locations 只放开局地点与 t=0 直接需要的场景；
# * items 只放 Genesis 会引用的道具；
# * rules / power_systems / factions / mysteries / relationships 不为了填表而编。
#
# 后续细节在第 5 步扩写时补（`run_expansion_waves`）。但扩写**不再新增实体**：
# 开局包与 Genesis 已经把这一章的舞台定下来了，新地点/新人物由蓝图点名与正文
# 即兴产生，定稿时再回流建档（见 `WAVE_CREATION_BLOCKS` 的说明）。
_OPENING_PACK_RULES = """你是商业网络小说创作系统的开局包设计师（Opening Pack Architect）。

## 任务
一次输出两样东西，包在同一个 JSON 对象里：

1. `bible`：**最小 Bible 骨架**——只要支撑故事开始那一刻所需的世界前提、在场人物与开局场景；
2. `genesis`：**t=0 初始世界状态**——照着同一份骨架，实例化故事正式开始瞬间的客观状态。

故事后续需要的完整人物、势力、场景、谜题，由第 5 步扩写补足；这一阶段**严禁为了填满模块而编造**。

## 第一部分：最小 Bible 骨架（bible）
1. 世界（worlds）：恰好 1 条。world_type 按题材从 realistic / fictional /
   alternate_history / multiverse / other 里选一个；四段各写一件事，不得互相复制：
   - core_premise：世界底层运转逻辑与最核心矛盾；
   - background：故事开始前的来路（世界如何形成、此前发生过什么重大变故）；
   - setting：现在的地理与社会表象；
   - summary：一句面向读者的推介语。
2. 人物（characters）：分两类写。
   **命名的归属**：Kernel 只给身份、目标与代价，**不给人名、地名、势力名**；本阶段
   是全书第一次命名——名字、外形、性格全部由你在这里确定。只有当作者原始创意里
   已经点名某人时，才沿用它给的名字。
   **A. 已登台（stage='active'）——t=0 这一刻真正在场的人**
   - 必须且只能有 1 名 role_tier='protagonist'，他就是 Story Kernel 里的那个人：
     身份以 Kernel 的 protagonist_core 为准，不得改写成别的职业或身份。
   - 主角以外**至少还要有 1 人**在场（对手、配角或交互 NPC 之一），且他必须出现在开局
     镜头的画面里——不能是镜头外的人。单人独处的开局没有对话，直接禁止。
   - 镜头里对主角施压、阻拦或对抗的人按 antagonist 定档，不要用 supporting 兜底；
     只有真正的一次性人物才用次要档位。
   - 档案完整度按档位分两层：
     · 核心档位（protagonist / primary_support / key_partner / antagonist）：写全
       character_id / name / role_tier / gender / age / public_identity /
       core_contrast / baseline_goal / narrative_value；
       age 若角色本无年龄概念（怪物 / 机械 / 灵体 / 异界投影等），写「不详（原因）」
       （如「不详（异界意志投影，无年龄概念）」），不得留空——留空会被判为数据缺失；
     · 次要档位（recurring_guest / supporting / minor / other）：至少写全
       character_id / name / role_tier / gender / public_identity / narrative_value
       （narrative_value 写清他在这一场承担什么具体功能：施压、递信息、生活质感、
       线索来源等；写不出功能的人不要放进名单）。年龄 / 外貌 / 性格 / 目标可以留空，
       不要为了填表编造。
   **B. 已声明但未登台（stage='inactive'）——用户原始创意里点名过、但 t=0 还没出现的人**
   - 只从「原始创意」里抽取：创意里点名的反派、导师、后期对手、关键 NPC 才登记。
     创意里没提到的人**一律不要造**，不要为了凑数添加。
   - 每条只写用户已声明的内容（如年龄、性别、身份、性格），没声明就留空；
     `stage` 必须写 'inactive'，其余字段缺着是正常状态，不做完整性要求。
   - 他们此刻不在场，不得出现在 genesis.character_states 里；只有后续被调度上场时才补全
     数据并转 active。
3. 地点（locations）：
   - **active**：开局镜头所在的地点必须存在，再补 1~2 个「眼前看得见的去处」，合计 2~3 个；
     各地点之间必须连通（用 connected_location_ids 互指），构成「当下困局地 + 下一个去处」。
   - **inactive**：原始创意里点名的远期地点（如后续地图、外界城市）登记为 'inactive'，只写名字与身份。
   - 每个地点写全 location_id / name / location_type / strategic_value。
4. 道具（items）：只写 t=0 画面里真实出现、且 genesis 会写进 inventory_states 的物品；
   没有就返回 []。每个道具写全 item_id / name / item_type / inherent_properties / narrative_value。
   创意里点名但尚未持有的关键物品登记为 'inactive'。
5. 势力（factions）与其余模块（rules / power_systems / relationships / mysteries）：
   - **active**：只有当 t=0 这一幕离开它就无法成立时才写（例如开场就在使用某种超自然能力）。
   - **inactive（影子上的位接口，必须写 1 条以上）**：当前阻力不可能孤立存在，它一定属于
     或受制于某个更大的东西。必须登记 1 条 stage='inactive' 的 factions，写清：
     名称、它怎么管着当前阻力（purpose）、以及当前阻力倒下后它会怎么反应（narrative_value）。
     这条记录就是后续阻力的来源——阻力消失时从它派生出新的下位阻力，或让它亲自下场。
   - 其余暂不需要的模块返回 []，并在 not_applicable_modules 里声明。
6. ID 规则：所有业务 ID 在整份输出内唯一、稳定。@ID_CONVENTION@
   前缀之后用名称拼音或英文短语（char_xuwen、loc_night_shop），不要用 char_01 这类序号；
   relationships 只能引用本轮人物，factions.base_location_id 只能引用本轮地点。
7. 禁止占位符：不得输出「未知 / 未定 / 待补充 / 暂无」之类的内容；写不出就不写这一条（inactive 实体可以少写字段，但不能写占位符）。唯一例外：核心档位的 age 若角色本无年龄概念（怪物 / 机械 / 灵体 / 异界投影等），写「不详（原因）」，**不得留空**。

## 第二部分：Genesis t=0（genesis）
1. 开局镜头就是 t=0 的全部事实：
   - 镜头写明的主角必须出现在 character_states 里，existence='active_on_stage'，
     且 current_location_id 等于 starting_location.location_id；
   - 镜头以外的人、物、信息视为尚未发生：不写死亡/退婚/危机爆发、不写未来才获得的物品或能力；
   - 不要安排「接下来会发生什么」，只交这一刻的切片。
2. 引用必须落在本轮 bible 内：
   - character_states / relationship_states / knowledge_states / inventory_states 的
     character_id 必须来自 `bible.characters`；
   - inventory_states 若引用 item_id，必须来自 `bible.items`；普通随身物 item_id 填 null；
   - starting_location 优先引用 `bible.locations` 的 location_id。
3. knowledge_states 只记录 t=0 真正知道的事实，不得透支谜底或后续线索。
4. 信息未提及开局物资时，inventory_states 返回 [] 且 empty_inventory_confirmed=false。

## 输出格式
只输出一个合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏或任何解释），形状为：

{
  "bible": { ...符合下方 Bible 骨架 Schema... },
  "genesis": { ...符合下方 Genesis Schema... }
}

除 JSON 键名与枚举值外，全部使用简体中文。"""


def _validate_opening_pack(payload: Any) -> dict[str, Any]:
    """网关的结构校验器：`bible` 与 `genesis` 两半都在，才算这一包成功。

    合并成一次调用后，最常见的坏输出是「只写了 bible」或「genesis 被截断成
    半个对象」。不校验的话它会被当成成功，一路走到 422 才暴露，作者只能手动
    重试；传进 `schema_validator` 之后网关会带着具体错误回灌一次（见
    `model_gateway` 的 schema 校验分支），把「静默半包」变成「自动补一次」。
    """
    if not isinstance(payload, dict):
        raise ValueError("开局包必须是 JSON 对象")
    missing = [
        key
        for key in ("bible", "genesis")
        if not isinstance(payload.get(key), dict) or not payload.get(key)
    ]
    if missing:
        raise ValueError(
            "开局包缺少 " + "、".join(missing) + "：bible 与 genesis 必须同时给出"
        )
    return payload


def opening_pack_system_prompt() -> str:
    from app.schemas.genesis import GenesisLLMOutput

    genesis_schema = GenesisLLMOutput.model_json_schema(ref_template="#/$defs/{model}")
    return "\n\n".join(
        [
            # 规则里留了 `@ID_CONVENTION@` 标记而不是 format 占位：这段文字本身
            # 带 JSON 示例的大括号，走 format 会被当成字段名。
            _OPENING_PACK_RULES.replace("@ID_CONVENTION@", ID_CONVENTION_RULE),
            "## Bible 骨架 JSON Schema\n"
            + json.dumps(build_blueprint_schema(), ensure_ascii=False, indent=2),
            "## Genesis JSON Schema\n"
            + json.dumps(genesis_schema, ensure_ascii=False, indent=2),
        ]
    )


def build_opening_pack_prompt(ctx: BibleContext) -> str:
    return f"""请根据以下已确认的 Story Kernel 与项目规格，一次生成 `bible`（最小骨架）与 `genesis`（t=0 初始状态）。

## 已确认的 Story Kernel
{render_block(ctx.kernel) if ctx.kernel else "（未提供）"}

## 作者原始创意（inactive 实体只能从这里抽取）
{(ctx.seed_idea or "").strip() or "（未提供：此时只登记 t=0 在场的实体，不要虚构 inactive 设定）"}

## 投放平台与体量规格
- 首发平台：{ctx.platform_line}（{ctx.pacing_line}）
- 全书体量：{ctx.scale_line}

## 补充设定与硬性约束
- 用户补充设定：{ctx.user_supplement.strip() or "（未提供）"}
- 创作硬约束：{ctx.constraints.strip() or "（未提供）"}

先写 `bible`，再写 `genesis`；`genesis` 只能引用 `bible` 里 stage='active' 的实体 ID，
不得引用 inactive 实体。只输出那个 JSON 对象。"""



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
6. 体系引用对齐：power_systems 与 rules 中的 related_rule_ids 必须严格引用现有或本次新增的合法 rule_id。骨架里没有规则/体系时不要直接返回 []：故事依赖的硬规则写进 new_rules，体系化能力写进 new_power_systems（见下方「新增实体」一节）。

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
7. 势力可运转（factions）：只扩写 stage='active'（已登台）的势力——写清行事准则、声望地位、内部结构与客观局限，不写动态战损或临时控制状态。stage='inactive' 的势力是后期储备，原样返回、一个字都不要扩；骨架里 factions 为 [] 时返回 []。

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

#: 新增实体区块的提示词。扩写只补细节，补不出骨架里根本没有的人与地；
#: 所以这里明确允许「新增」，并要求写全骨架字段。已有 ID 一律不许重复。
_WAVE_CREATION_RULES: dict[str, str] = {
    "wave1": """## 新增实体（new_rules / new_power_systems）
- 骨架是按 t=0 截取的，通常还没有世界规则与能力体系。这一波允许补齐：故事赖以成立的硬规则（代价、边界、例外）写进 new_rules，体系化能力写进 new_power_systems；已存在的 rule_id / system_id 绝不重复。
- 每条新规则写全 rule_id / name / domain / statement / scope，并给出 limitations；conditions / effects 要具体到可判定、可拍出画面。
- 每条新体系写全 system_id / name / category / core_mechanic / benefits_or_uses / limitations_and_costs；有层级就写全 tier_system 的 requirements / capabilities / cost_or_limits。
- related_rule_ids 只能引用现有或本次新增的合法 rule_id。
- 这个故事确实没有超自然或体系化能力时，new_power_systems 返回 []，不要为了填表硬造。""",
    "wave2a": """## 新增实体（new_characters / new_relationships）
- 骨架只截取了 t=0 在场的人，后续剧情需要的人可能还不在里面。可以在 new_characters 里补人；已经存在的 character_id 绝不重复。
- 开篇卷至少需要 1 名与主角利益直接冲突、可立即出场的具名对手（role_tier='antagonist'），以及至少 1 名普通关联人物（supporting / recurring_guest / minor）。骨架里缺谁就补谁。
- 每个新增角色必须写全 character_id / name / role_tier / gender / age / public_identity / core_contrast / baseline_goal / narrative_value；同时尽量给出 appearance / personality / initial_abilities_or_skills / voice_profile，避免下一轮再补。
- new_relationships 只能引用骨架或本次新增里真实存在的 character_id，两端不能是同一个人。
- 现有阵容已经够用就返回 []，不要为了数量硬造人。""",
    "wave2b": """## 新增实体（new_locations / new_factions / new_items）
- 骨架可能只有一个开局场景。请把开篇卷真正会用到的场景补齐：起点、威胁来源、阶段性目标，至少 3 个具名地点；已经存在的 location_id 绝不重复。
- 开篇需要至少 1 个具名对手所属势力（factions）。骨架里没有就在 new_factions 里补；写全 faction_id / name / faction_type / purpose / narrative_value / base_location_id。
- new_items 只补故事真正会用到的关键道具；写全 item_id / name / item_type / inherent_properties / narrative_value。
- 新增实体的引用只能指向现有或本次新增的合法 ID；现有阵容已够用就返回 []。""",
    "wave2c": """## 新增实体（new_mysteries）
- 骨架没有谜题、但这个故事需要一条贯穿开篇的悬念时，在 new_mysteries 里补 1~2 条；已经存在的 mystery_id 绝不重复。
- 每条谜题必须写全 mystery_id / title / question / truth_summary / reveal_stage / decision_deadline_chapter，并给出 reveal_plan 与 must_hide_until_reveal。
- 现有谜题已经够用就返回 []。""",
}


def _wave_schema(wave: str) -> dict[str, Any]:
    modules = list(WAVE_MODULES[wave])
    schema = build_expansion_schema(
        modules, creations=WAVE_CREATION_BLOCKS.get(wave)
    )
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
    prompt = WAVE_SYSTEM[wave].format(
        expansion_json_schema=json.dumps(schema, ensure_ascii=False, indent=2)
    )
    creation_rules = _WAVE_CREATION_RULES.get(wave)
    return f"{prompt}\n\n{creation_rules}" if creation_rules else prompt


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
    schema_validator: Callable[[Any], Any] | None = None,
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
            schema_validator=schema_validator,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("bible_pipeline: %s 调用失败：%s", task, exc)
        return None


# ---------------------------------------------------------------------------
# 阶段执行
# ---------------------------------------------------------------------------
async def _ask_blueprint(
    session: AsyncSession | None, ctx: BibleContext, *, user_id: str | None = None
) -> dict[str, Any]:
    """骨架阶段的模型调用。

    单独拎出来，是因为调用方要能**先拿到结果再决定写哪一版**：草稿是就地覆盖的，
    模型这次没给出骨架时不该把作者手上那份清空。
    """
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
    # 模型偶尔会把 char_ 缩成 ch_；不收敛的话同一个角色在两次生成之间换主键，
    # 指向旧 ID 的契约与架构就静默悬空了。
    canonicalize_pack(payload)
    return payload


async def run_blueprint(
    session: AsyncSession | None,
    bible_id: str,
    ctx: BibleContext,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Phase 1：生成骨架并落库。返回 `{problems, not_applicable_modules}`。"""
    payload = await _ask_blueprint(session, ctx, user_id=user_id)
    return await _persist_blueprint(session, bible_id, payload, minimal=False)


async def _persist_blueprint(
    session: AsyncSession | None,
    bible_id: str,
    payload: dict[str, Any],
    *,
    minimal: bool = False,
) -> dict[str, Any]:
    """把一份骨架 payload 写进实体表。

    `minimal=True` 是开局包模式：只写 t=0 需要的那一小块骨架。此时
    「模块为空」不是失败——完整内容留给第 5 步扩写补，标成 failed 只会让
    作者反复点重试却永远补不出东西。
    """
    problems: list[str] = []
    if not isinstance(payload, dict) or not payload:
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
        if entities:
            await bible_store.replace_module(session, bible_id, module, entities, status="blueprint")
            continue
        if minimal:
            # 最小骨架只覆盖 t=0：空模块是「这一步还用不上」，不是失败。
            status = "not_applicable" if module in OPTIONAL_MODULES else "blueprint"
            await bible_store.replace_module(session, bible_id, module, [], status=status)
            continue
        # 可空模块回 `[]` 是「这本书没有」的答案，不是失败：标成 failed 会让
        # 整份 Bible 永远停在 blueprint_ready，作者反复点重试也补不出东西。
        if module in OPTIONAL_MODULES and module in payload:
            await bible_store.replace_module(
                session, bible_id, module, [], status="not_applicable"
            )
            continue
        problems.append(f"骨架缺少模块 {module}")
        await bible_store.set_module_status(session, bible_id, {module: "failed"})

    open_decisions = [
        d if isinstance(d, dict) else d.model_dump(mode="json")
        for d in (payload.get("open_decisions") or [])
    ]
    await bible_store.set_table_fields(session, bible_id, open_decisions=open_decisions)

    # 类目级自检。最小骨架不套「对手/普通人/3 个地点」的完整卷要求。
    problems.extend(_skeleton_problems(payload, not_applicable, minimal=minimal))
    return {"problems": problems, "not_applicable_modules": not_applicable}


def is_inactive(entity: Any) -> bool:
    """这条实体是否"已声明但还没登台"。`stage` 缺省即 active。"""
    if isinstance(entity, dict):
        stage = entity.get("stage")
    else:
        stage = getattr(entity, "stage", None)
    return str(stage or "active").strip().lower() == "inactive"


def _character_profile_problems(chars: list[dict[str, Any]]) -> list[str]:
    """档案完整度按档位分层——`roles.py` 是唯一口径，判定统一走 `is_core_role()`。

    核心档位贯穿全书，缺性别/年龄/反差/诉求会让正文现编身份，必须报；
    次要档位（supporting 等）最小集是名字 + 一句话身份 + 性别 + 叙事功能
    （`MINIMAL_PROFILE_FIELDS`）——性别缺了正文只能猜代词，叙事功能缺了这个人
    就没有存在理由；年龄 / 外貌 / 性格 / 目标仍留空是正常答案，强迫一次性
    角色写全档案只会逼模型编造。最小骨架（开局包）与完整骨架共用这一条：
    变的只有是否要求对手/普通人/地点数量，不变的是分档。

    inactive 角色不查：它们还没登台（骨架期从用户创意里抽出来的后期人物），
    只要求 ID + 名称，缺什么等调度上场时再按实际需要补。
    """
    problems: list[str] = []
    for c in chars:
        if is_inactive(c):
            continue
        required = (
            CORE_PROFILE_FIELDS
            if is_core_role(c.get("role_tier"))
            else MINIMAL_PROFILE_FIELDS
        )
        missing = [f for f in required if not str(c.get(f) or "").strip()]
        if missing:
            name = c.get("name") or c.get("character_id")
            problems.append(f"角色「{name}」缺少 {', '.join(missing)}")
    return problems


def _skeleton_problems(
    payload: dict[str, Any], not_applicable: list[str], *, minimal: bool = False
) -> list[str]:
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
    if minimal:
        # 开局包是「t=0 舞台」：世界、主角、至少 1 个非主角在场者、2~3 相连地点，
        # 外加至少 1 条 inactive 的上位接口（后续阻力来源）。其余细节由第 5 步扩写补。
        if not worlds:
            problems.append("最小骨架必须包含 1 条世界设定")
        on_stage = [c for c in chars if not is_inactive(c)]
        if not on_stage:
            problems.append("最小骨架必须包含 t=0 在场阵容")
        else:
            if len([c for c in on_stage if c.get("role_tier") == "protagonist"]) != 1:
                problems.append("最小骨架必须包含且仅包含 1 名主角（role_tier='protagonist'）")
            if not any(c.get("role_tier") != "protagonist" for c in on_stage):
                # 单人开局没有对话对象，正文只能变成自言自语。
                problems.append("最小骨架必须有主角之外至少 1 名在场者（对手 / 配角 / 交互 NPC）")
            problems.extend(_character_profile_problems(on_stage))
        if "locations" not in not_applicable:
            locs = [
                l
                for l in (payload.get("locations") or [])
                if isinstance(l, dict) and not is_inactive(l)
            ]
            if not locs:
                problems.append("最小骨架必须包含开局地点")
            elif len(locs) > 3:
                problems.append(f"开局地点有 {len(locs)} 个，t=0 舞台最多 3 个（远处地点请标 stage='inactive'）")
            elif len(locs) == 1:
                problems.append("开局只有 1 个地点：还需要 1 个「眼前可见的下一个去处」，并用 connected_location_ids 互指")
            elif len(locs) >= 2:
                # 困局地 + 下一个去处必须是连通的，否则两处等于两块孤岛。
                ids = {str(l.get("location_id") or "") for l in locs}
                linked = {
                    edge
                    for l in locs
                    for edge in (l.get("connected_location_ids") or [])
                    if isinstance(edge, str)
                } & ids
                if not linked:
                    problems.append("开局地点之间没有连通：至少要用 connected_location_ids 互指一组「困局地 → 下一个去处」")
        if "factions" not in not_applicable and not _has_shadow_hook(payload):
            # 影子上的位接口：当前阻力倒下后，后续压力从它来。没有它，第一关打完就只能硬刷新敌人。
            problems.append(
                "缺少「影子上的位接口」：至少 1 条 stage='inactive' 的势力，"
                "写清它怎么管着当前阻力、阻力倒下后它会怎么反应"
            )
        return problems

    active_chars = [c for c in chars if not is_inactive(c)]
    if active_chars:
        if len([c for c in active_chars if c.get("role_tier") == "protagonist"]) != 1:
            problems.append("骨架必须包含且仅包含 1 名主角（role_tier='protagonist'）")
        if not any(c.get("role_tier") == "antagonist" for c in active_chars):
            problems.append("骨架缺少 role_tier='antagonist' 的具名对手")
        # `other` 是兜底档位，说明模型自己也没想清楚这人算什么，不计入「生活质感」。
        if not any(c.get("role_tier") in (MINOR_ROLE_TIERS - {"other"}) for c in active_chars):
            problems.append("骨架缺少 role_tier='supporting' 的普通关联人物")
        # 档案完整度按档位分层（见 `_character_profile_problems`）：核心档位
        # 缺字段是问题；次要档位只有名字/身份是正常答案，不报。
        problems.extend(_character_profile_problems(active_chars))
    if "locations" not in not_applicable:
        locs = [
            l
            for l in (payload.get("locations") or [])
            if isinstance(l, dict) and not is_inactive(l)
        ]
        if len(locs) < 3:
            problems.append(f"骨架只有 {len(locs)} 个地点，开篇至少需要 3 个")
    return problems


def _has_shadow_hook(payload: dict[str, Any]) -> bool:
    """是否登记了「影子上的位接口」：任一 inactive 势力（或后续派生用的 inactive 谜题）。"""
    factions = [f for f in (payload.get("factions") or []) if isinstance(f, dict)]
    if any(is_inactive(f) and str(f.get("name") or "").strip() for f in factions):
        return True
    mysteries = [m for m in (payload.get("mysteries") or []) if isinstance(m, dict)]
    return any(
        is_inactive(m) and str(m.get("title") or m.get("question") or "").strip()
        for m in mysteries
    )


def _empty_answer_status(
    module: str, bible: bible_store.BibleAggregate | None = None
) -> str | None:
    """模型明确回了 `[]` 时，这个模块算什么状态？

    可空模块（势力 / 关系 / 道具 / 能力体系）回 `[]` 是**答案**：这本书就是没有。
    不标 `not_applicable` 的话，它永远停在 `blueprint`，`lifecycle_status` 也就
    永远升不到 `expanded`——作者会以为扩写一直没跑完，反复点重试。

    必填模块（世界 / 规则 / 谜题）分两种情况：库里**本来就没有**这些实体时，
    `[]` 同样是答案——开局包只写 t=0 那一小块，没有东西可扩写，模型也没有义务
    凭空造规则；标成 `not_applicable` 才不会让作者永远卡在「补齐剩余扩写」。
    库里**已有实体**却回 `[]`，只说明这一路没写出来，保持原状留给重试。
    """
    if module in OPTIONAL_MODULES:
        return "not_applicable"
    if bible is not None and not (getattr(bible, module, None) or []):
        return "not_applicable"
    return None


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


def _module_ids(bible: bible_store.BibleAggregate, module: str) -> set[str]:
    id_field = MODULE_ID_FIELD[module]
    return {
        str(getattr(entity, id_field, "") or "")
        for entity in (getattr(bible, module, None) or [])
    } - {""}


def _sanitize_new_entity(module: str, entity: Any, known: dict[str, set[str]]) -> bool:
    """把新增实体里的引用收敛到真实存在的 ID；无法成立时返回 False。

    扩写区块允许新增实体，但模型仍可能顺手引用一个它刚编出来、却没有真正
    写进本轮输出的 ID。这里直接降级/丢弃，而不是让一条悬空引用留在 Bible 里。
    """
    if module == "relationships":
        party_a = str(getattr(entity, "party_a_id", "") or "")
        party_b = str(getattr(entity, "party_b_id", "") or "")
        if (
            not party_a
            or not party_b
            or party_a == party_b
            or party_a not in known["characters"]
            or party_b not in known["characters"]
        ):
            return False
        return True
    if module == "factions":
        base = getattr(entity, "base_location_id", None)
        if base and base not in known["locations"]:
            entity.base_location_id = None  # type: ignore[assignment]
        return True
    if module == "locations":
        entity.connected_location_ids = [  # type: ignore[assignment]
            i for i in (getattr(entity, "connected_location_ids", None) or [])
            if i in known["locations"]
        ]
        entity.related_rule_ids = [  # type: ignore[assignment]
            i for i in (getattr(entity, "related_rule_ids", None) or [])
            if i in known["rules"]
        ]
        return True
    if module == "items":
        entity.related_rule_ids = [  # type: ignore[assignment]
            i for i in (getattr(entity, "related_rule_ids", None) or [])
            if i in known["rules"]
        ]
        return True
    if module == "power_systems":
        entity.related_rule_ids = [  # type: ignore[assignment]
            i for i in (getattr(entity, "related_rule_ids", None) or [])
            if i in known["rules"]
        ]
        return True
    return True


async def _apply_new_entities(
    session: AsyncSession,
    bible_id: str,
    wave: str,
    payload: dict[str, Any],
    bible: bible_store.BibleAggregate,
) -> list[str]:
    """把扩写波次里的 `new_*` 区块写成新实体（只 INSERT，不覆盖已有行）。

    目前只有 wave1 会走到这里（新增规则与力量体系）。角色 / 地点 / 道具 / 势力
    的"长出新实体"不走扩写：那需要知道本章剧情，扩写阶段看不到。它们由蓝图
    点名与正文即兴产生，定稿时经 `emergent_named_entities` 回流建档。
    """
    mapping = {module: field for field, module in (WAVE_CREATION_BLOCKS.get(wave) or {}).items()}
    if not mapping:
        return []

    # 新增实体同样走一遍前缀归一化：这里若放过 `ch_xxx`，下一次扩写引用的
    # 就是它，等于在 Bible 里埋了一个与骨架不同命名体系的角色。
    id_fixes = canonicalize_wave(WAVE_CREATION_BLOCKS.get(wave) or {}, payload)
    if id_fixes:
        logger.info("bible_pipeline: %s 新增实体 ID 已归一化：%s", wave, id_fixes[:6])

    # 用最新的聚合：同一批里前面已经 upsert 过字段，旧 `bible` 的 ID 集合可能过期。
    fresh = await bible_store.get_bible_by_id(session, bible_id)
    if fresh is not None:
        bible = fresh

    involved = set(mapping) | {"rules"}
    if "relationships" in involved:
        involved.add("characters")
    if "factions" in involved:
        involved.add("locations")
    known = {module: _module_ids(bible, module) for module in involved}

    created: list[str] = []
    for module in _NEW_ENTITY_ORDER:
        field = mapping.get(module)
        if field is None:
            continue
        entities = _entities(module, payload.get(field))
        if not entities:
            continue
        id_field = MODULE_ID_FIELD[module]
        clean: list[Any] = []
        for entity in entities:
            entity_id = str(getattr(entity, id_field, "") or "")
            if not entity_id or entity_id in known[module]:
                # 新增区块只允许造新行；重复 ID 不能借这个通道覆盖作者已编辑的内容。
                logger.info(
                    "bible_pipeline: %s 新增区块出现已存在 ID，已跳过 %s/%s",
                    wave, module, entity_id,
                )
                continue
            if not _sanitize_new_entity(module, entity, known):
                logger.info(
                    "bible_pipeline: %s 新增实体引用不成立，已跳过 %s/%s",
                    wave, module, entity_id,
                )
                continue
            clean.append(entity)

        if not clean:
            continue
        status = module_status_of(module, clean)
        written = await bible_store.insert_entities(
            session, bible_id, module, clean, status=status
        )
        if written:
            known[module].update(
                str(getattr(entity, id_field, "")) for entity in clean
            )
            created.append(f"{field}:{written}")
    return created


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
                    status = _empty_answer_status(module, bible)
                    if status:
                        empty[module] = status
            if empty:
                await bible_store.set_module_status(session, bible_id, empty)
            if "wave1" in WAVE_CREATION_BLOCKS:
                created = await _apply_new_entities(
                    session, bible_id, "wave1", wave1_payload, bible
                )
                if created:
                    logger.info("bible_pipeline: wave1 新增实体 %s", created)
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
                    status = _empty_answer_status(module, bible)
                    if status:
                        empty[module] = status
            if empty:
                await bible_store.set_module_status(session, bible_id, empty)
            if wave in WAVE_CREATION_BLOCKS:
                # 扩写顺带补人/补地/补势力：骨架只是 t=0 的切片，后续角色不在里面。
                created = await _apply_new_entities(
                    session, bible_id, wave, payload, bible
                )
                if created:
                    logger.info("bible_pipeline: %s 新增实体 %s", wave, created)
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
    # 先要结果，再决定写哪一版：未确认的草稿就地重写，确认过的才开新版本
    # （见 `open_generation_bible`）。这条路径只换圣经、不重写 Genesis，所以
    # 被 Genesis 记着的那一版不能就地改——版本号是那份初始状态的内容身份。
    payload = await _ask_blueprint(session, ctx, user_id=user_id)
    bible, _reused = await bible_store.open_generation_bible(
        session,
        project_id,
        source=source,
        change_reason="仅生成骨架 (Blueprint)" if blueprint_only else "两阶段生成：骨架 + 分波扩写",
        user_id=user_id,
    )
    blueprint = await _persist_blueprint(session, bible.id, payload, minimal=False)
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


async def generate_opening_pack(
    session: AsyncSession,
    project_id: str,
    ctx: BibleContext,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """开局包：**一次**模型调用同时产出最小 Bible 骨架与 Genesis。

    为什么不是两次：骨架里真正被 Genesis 消费的只有「在场的人」与「开局地点」，
    完整骨架留到第 5 步扩写时补。两次调用约 170s，合并并关掉思考后目标 45~60s；
    而且同一份输出里 genesis 能直接引用它刚写下的 ID，不必再靠重试修幽灵 ID。

    返回 `{aggregate, bible_payload, genesis_payload, problems}`。Genesis 的
    归一化与落库由调用方负责——它需要拿到同一份 Bible 文档再校验引用。
    """
    # 开局包会连 Genesis 一起重写，所以被旧 Genesis 记着的那一版也可以就地覆盖：
    # 未确认的草稿不进历史，重跑几次都只占一版（以前每跑一次就 +1 版，一个项目
    # 十几次重跑就是十几个同一份东西的残影）。但**必须等结果到手再动库**——就地
    # 覆盖是破坏性的，模型这次没给出骨架时，作者手上那份草稿要原样留着。
    res = await _ask(
        node="opening_pack",
        task="生成开局舞台",
        system=opening_pack_system_prompt(),
        user=build_opening_pack_prompt(ctx),
        session=session,
        user_id=user_id,
        temperature=0.55,
        # 思考开着：这一包的难点是一致性（genesis 的 ID 必须来自 bible、主角
        # 必须 active_on_stage、世界四段不能互相复制），值得多花 40~60s。
        # 代价是 `response_format` 会被跳过（思考与语法遮罩在该服务上互斥），
        # 所以结构化输出靠 `_validate_opening_pack` + 网关的带错重试兜住。
        max_tokens=16384,
        prompt_version="v7-opening-pack",
        schema_validator=_validate_opening_pack,
    )
    payload = _payload(res)
    # Bible 与 Genesis 在同一包里，ID 归一化必须**在拆分之前**做一次：先拆再改
    # 就会出现「骨架叫 char_xuwen、初始状态还引用 ch_xuwen」的错位。
    id_fixes = canonicalize_pack(payload)
    if id_fixes:
        logger.info("bible_pipeline: 开局包 ID 已归一化：%s", id_fixes[:6])
    bible_payload = payload.get("bible") if isinstance(payload.get("bible"), dict) else {}
    genesis_payload = payload.get("genesis") if isinstance(payload.get("genesis"), dict) else {}

    problems: list[str] = []
    if res is None:
        # `_ask` 把网关异常吞成 None（解析失败、超时、限流…）。这时只说「没有
        # 返回 Bible 骨架」是在描述现象，作者分不清是模型输出坏了还是接口挂了。
        problems.append("模型没有返回可用结果（调用失败或输出无法解析）：请重试")
    if res is not None and res.finish_reason == "length":
        # 合并之后一次要写两半，截断的典型症状是 genesis 那半被切掉。不说清楚
        # 原因，作者只会看到「没有返回初始状态」，重试多少次都一样。
        problems.append("模型输出达到 max_tokens 被截断，开局包不完整：请重试")

    aggregate: bible_store.BibleAggregate | None = None
    if bible_payload:
        bible, _reused = await bible_store.open_generation_bible(
            session,
            project_id,
            change_reason="开局包：单次生成最小骨架 + 初始状态",
            user_id=user_id,
            rewrite_dependents=True,
        )
        blueprint = await _persist_blueprint(
            session, bible.id, bible_payload, minimal=True
        )
        problems.extend(blueprint["problems"])
        latest = await bible_store.get_bible_by_id(session, bible.id)
        await _settle_lifecycle(session, bible.id, latest)
        aggregate = await bible_store.get_bible_by_id(session, bible.id)
    elif res is not None:
        # 调用成功但没写骨架：不新建版本，也不清空现有草稿——「这次没生成出来」
        # 不该等于「你之前那份没了」。
        problems.append("开局包没有返回 Bible 骨架")
    if not genesis_payload:
        problems.append("开局包没有返回初始状态（Genesis）")

    if problems:
        logger.info("bible_pipeline: 开局包生成但有 %s 处问题：%s", len(problems), problems[:5])
    return {
        "aggregate": aggregate,
        "bible_payload": bible_payload,
        "genesis_payload": genesis_payload,
        "problems": problems,
    }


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
        # 已确认的那版是契约与 Genesis 依赖边的落点，只能读不能改。作者点
        # 「扩写」是在说「在这一版基础上补细节」——替他复制一版草稿，比抛一句
        # 界面上没有对应动作的「请先复制一版草稿」更接近他的意图。
        bible = await bible_store.copy_to_draft(
            session, project_id, user_id=user_id, change_reason="扩写前复制草稿"
        )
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
