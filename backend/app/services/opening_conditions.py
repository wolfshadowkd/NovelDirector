"""OpeningAnchorProposal 与 Opening Conditions（开局锚点提案与初始条件）。

Step 3A：开局锚点提案（OpeningAnchorProposal）
定位：先基于 Kernel 和 Bible 排出因果时间轴，给出 2~4 个真正不同的开局切入时刻供作者（或默认规则）拍板。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.db.session import fetch_one
from app.schemas.opening_conditions import (
    AnchorOption,
    OpeningAnchorProposal,
    OpeningConditionsDocument,
    OpeningConditionsView,
    StoryMilestone,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import prune_bible_for_prompt, render_block

logger = logging.getLogger("noveldirector.opening_conditions")

ARTIFACT_VERSION = "2.0"

# ===========================================================================
# Step 3A: Prompts
# ===========================================================================

OPENING_ANCHOR_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的 Opening Anchor Designer。

## 任务
根据 Story Kernel 与 Core Bible，梳理故事前期前提所包含的因果里程碑事件，并设计 2~4 个在叙事节奏上真正不同的开局切入点（Opening Anchor），供作者选择故事正式落笔的第一幕。

## 核心原则
1. 先排时间轴，再切开局点：
   - 将前提中蕴含的关键前置事件按先后因果拆解为有序里程碑（M1, M2, ...）。
   - 每个候选锚点必须精确切分时间轴：锚点之前已发生的里程碑放入 occurred_milestone_ids，锚点之后才会发生的放入 excluded_milestone_ids；两者顺序拼接必须严格等于完整的 story_milestones 列表，禁止跳序或重叠。
2. 候选必须具备实质性的叙事差异：
   - 不同选项应代表不同的商业网文开篇结构（如：日常铺垫推进式、危机爆发切入式、核心机制触发后倒叙/悬念式等），禁止给出仅相差几分钟的无效选项。
3. 严禁虚构新设定：所有涉及的人物、道具、地点必须严格沿用 Bible 中的既有名称与 ID，不得自行改名或新增未提及的核心元素。
4. 若用户已指定开局偏好，优先将符合偏好的切入点设为推荐项（is_recommended: true）。
5. 开局画面（opening_scene_preview）必须严格限定在当前锚点时刻（t=0）的真实物理切入画面，严禁在开局画面中提前描写或剧透 excluded_milestone_ids 中的未来事件！开局画面只能包含已发生（occurred_milestone_ids）之后的状态与当前正在发生的动作。
6. 思考与推演收敛硬约束（Thinking Discipline）：
   - 聚焦时间轴与节奏差异：思考过程紧扣里程碑划分与各锚点的商业叙事抓手，严禁逐条复述输入资料。
   - 内部思考控制在 1500~2500 字以内：快速敲定里程碑划分与切入差异即可。
   - 严禁在思考过程中提前起草完整 JSON 草稿或伪代码；想清各锚点结构后立刻结束思考，直接输出最终合法 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 `{`，尾字符为 `}`，禁止 Markdown 围栏或额外解释）：

{
  "story_milestones": [
    {
      "milestone_id": "string（按时间顺序依次编号：M1, M2, M3...）",
      "summary": "string（25字以内，客观描述该阶段发生的核心前提事件）"
    }
  ],
  "anchor_options": [
    {
      "option_id": "string（A | B | C | D）",
      "label": "string（20字以内，用本作具体事件定位该开局时刻）",
      "opening_scene_preview": "string（40字以内，具体画面：谁在什么环境下正在做什么）",
      "pacing_note": "string（该开局在网文黄金三章节奏与悬念抓手上的优势/代价）",
      "occurred_milestone_ids": ["string（开局前已发生或正处于背景中的里程碑ID，必须是 story_milestones 的连续前缀）"],
      "excluded_milestone_ids": ["string（开局时尚未发生、严禁写入初始状态的未来里程碑ID，必须是剩余连续后缀）"],
      "is_recommended": "boolean（恰好有一项为 true）"
    }
  ]
}
"""

OPENING_ANCHOR_USER_PROMPT = """\
## Story Kernel
<story_kernel>
{{story_kernel_json}}
</story_kernel>

## Core Bible
<core_bible>
{{bible_json}}
</core_bible>

## 用户指定的开局偏好
<user_opening_preference>
{{user_opening_preference_or_none}}
</user_opening_preference>

请生成开局里程碑与候选锚点 JSON。
"""


def _ctx_block(value: Any) -> str:
    """紧凑 DSL（不再是缩进 JSON）。见 `services/prompt_format.py`。"""
    return render_block(value)


OPENING_STYLE_LABELS: dict[str, str] = {
    "auto": "AI自动推荐（根据题材特性与黄金三章商业爽点推荐最佳切入点）",
    "chronological": "顺叙从零开局（从主角日常或初始状态平稳起步，首章着重刻画主角性格与生活环境，随后引入异动；优先推荐无前置事件 occurred: [] 的开局点）",
    "chronological_from_zero": "顺叙从零开局（从主角日常或初始状态平稳起步，首章着重刻画主角性格与生活环境，随后引入异动；优先推荐无前置事件 occurred: [] 的开局点）",
    "in_medias_res": "突发危机/强冲突切入（开局直接面临生死抉择或重大异动危机，黄金三章快速抓住眼球；优先推荐高冲突切入点）",
    "crisis_in_medias_res": "突发危机/强冲突切入（开局直接面临生死抉择或重大异动危机，黄金三章快速抓住眼球；优先推荐高冲突切入点）",
    "flashback": "倒叙/悬念切入（开局呈现核心机制触发后的震撼结果或终局残片，迅速制造强悬念再拉回展开）",
    "flashback_suspense": "倒叙/悬念切入（开局呈现核心机制触发后的震撼结果或终局残片，迅速制造强悬念再拉回展开）",
}


def build_anchor_proposal_prompt(
    *,
    kernel: Any,
    bible: Any,
    user_opening_preference: str | list[str] | None = None,
    opening_style: str | None = None,
) -> tuple[str, str]:
    pref_parts = []
    if opening_style and opening_style in OPENING_STYLE_LABELS:
        pref_parts.append(f"开局切入风格偏好：{OPENING_STYLE_LABELS[opening_style]}")
    if isinstance(user_opening_preference, list):
        pref_parts.extend([p.strip() for p in user_opening_preference if p and p.strip()])
    elif user_opening_preference and str(user_opening_preference).strip():
        pref_parts.append(str(user_opening_preference).strip())

    pref_str = "\n".join(pref_parts).strip()

    user_text = (
        OPENING_ANCHOR_USER_PROMPT.replace("{{story_kernel_json}}", _ctx_block(kernel))
        .replace("{{bible_json}}", _ctx_block(prune_bible_for_prompt(bible)))
        .replace("{{user_opening_preference_or_none}}", pref_str or "无特定偏好，按商业网文黄金三章节奏推荐最佳切入点。")
    )
    return OPENING_ANCHOR_SYSTEM_PROMPT, user_text


def _parse_json_text(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0].strip()
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        text = text[first_brace : last_brace + 1]
    try:
        return json.loads(text)
    except Exception:
        return None


def _fallback_anchor_proposal(kernel: Any = None, bible: Any = None) -> OpeningAnchorProposal:
    """当模型返回失败时提供的兜底提案。"""
    milestones = [
        StoryMilestone(milestone_id="M1", summary="世界出现异化征兆与危机前置背景"),
        StoryMilestone(milestone_id="M2", summary="主角在初始据点察觉异动"),
        StoryMilestone(milestone_id="M3", summary="突发危机爆发，主角被迫做出选择"),
    ]
    options = [
        AnchorOption(
            option_id="A",
            label="异动初现（铺垫切入）",
            opening_scene_preview="主角在初始地点整理物资，尚未觉察即将降临的危机",
            pacing_note="节奏平稳，利于展开世界观与主角人设",
            occurred_milestone_ids=["M1"],
            excluded_milestone_ids=["M2", "M3"],
            is_recommended=True,
        ),
        AnchorOption(
            option_id="B",
            label="危机爆发瞬间（强冲突切入）",
            opening_scene_preview="警报轰鸣，危机直接冲击据点，主角被迫立即行动",
            pacing_note="黄金三章高抓手，开局即大冲突大悬念",
            occurred_milestone_ids=["M1", "M2"],
            excluded_milestone_ids=["M3"],
            is_recommended=False,
        ),
    ]
    return OpeningAnchorProposal(story_milestones=milestones, anchor_options=options)


def normalize_anchor_proposal(raw_payload: Any, opening_style: str | None = None) -> OpeningAnchorProposal:
    """清洗与校验 LLM 产出的开局提案，确保数学级时间轴切分，并结合开局偏好锁定推荐项。"""
    parsed = _parse_json_text(raw_payload) if isinstance(raw_payload, str) else raw_payload
    if not isinstance(parsed, dict):
        raise HardValidationFailed(f"开局锚点提案: 模型返回内容不是合法的 JSON 对象 (dict)，实际为 {type(parsed).__name__}，请重试")

    raw_milestones = parsed.get("story_milestones")
    if not isinstance(raw_milestones, list) or len(raw_milestones) < 2:
        raise HardValidationFailed("开局锚点提案: 模型返回的 story_milestones 缺失或少于 2 个阶段，请重试")

    milestones: list[StoryMilestone] = []
    seen_ids = set()
    for idx, item in enumerate(raw_milestones):
        if not isinstance(item, dict):
            continue
        mid = str(item.get("milestone_id") or f"M{idx + 1}").strip().upper()
        if not mid.startswith("M"):
            mid = f"M{idx + 1}"
        if mid in seen_ids:
            mid = f"M{idx + 1}"
        seen_ids.add(mid)
        summary = str(item.get("summary") or f"第{idx + 1}阶段前提事件")[:60]
        milestones.append(StoryMilestone(milestone_id=mid, summary=summary))

    if len(milestones) < 2:
        raise HardValidationFailed("开局锚点提案: 有效里程碑少于 2 个，请重试")
    if len(milestones) > 16:
        milestones = milestones[:16]

    ordered_ids = [m.milestone_id for m in milestones]

    raw_options = parsed.get("anchor_options")
    if not isinstance(raw_options, list) or len(raw_options) < 2:
        raise HardValidationFailed("开局锚点提案: 模型返回的 anchor_options 缺失或少于 2 个候选开局，请重试")

    options: list[AnchorOption] = []
    recommended_set = False

    for idx, opt in enumerate(raw_options):
        if not isinstance(opt, dict):
            continue
        oid = str(opt.get("option_id") or chr(ord("A") + idx)).strip().upper()
        label = str(opt.get("label") or f"开局方案 {oid}")[:40]
        preview = str(opt.get("opening_scene_preview") or "故事正式展开的第一幕场景")[:100]
        pacing = str(opt.get("pacing_note") or "适合节奏与悬念推进")

        raw_occurred = opt.get("occurred_milestone_ids")
        raw_excluded = opt.get("excluded_milestone_ids")

        occurred_candidates: list[str] = []
        if isinstance(raw_occurred, list):
            occurred_candidates = [str(x).strip().upper() for x in raw_occurred if x]

        excluded_candidates: list[str] = []
        if isinstance(raw_excluded, list):
            excluded_candidates = [str(x).strip().upper() for x in raw_excluded if x]

        # 1. 优先检查模型输出是否已经是严格合法的连续前缀 + 后缀划分
        if (
            isinstance(raw_occurred, list)
            and isinstance(raw_excluded, list)
            and occurred_candidates + excluded_candidates == ordered_ids
        ):
            occurred = occurred_candidates
            excluded = excluded_candidates
        # 2. 显式空列表：明确代表开局前尚未发生任何前置里程碑（故事从零开始顺叙）
        elif isinstance(raw_occurred, list) and len(raw_occurred) == 0:
            occurred = []
            excluded = list(ordered_ids)
        # 3. 自愈切分：根据 occurred_candidates 匹配 ordered_ids 的最大连续前缀
        else:
            cut_idx = 0
            for i, mid in enumerate(ordered_ids):
                if i < len(occurred_candidates) and occurred_candidates[i] == mid:
                    cut_idx = i + 1
                else:
                    break

            # 仅在非显式空列表且未能匹配出合法前缀时，按选项序数进行分段切分
            if cut_idx == 0 and not (isinstance(raw_occurred, list) and len(raw_occurred) == 0):
                cut_idx = min(idx + 1, len(ordered_ids) - 1)

            occurred = ordered_ids[:cut_idx]
            excluded = ordered_ids[cut_idx:]

        is_rec = bool(opt.get("is_recommended"))
        if is_rec and not recommended_set:
            recommended_set = True
        elif is_rec and recommended_set:
            is_rec = False

        options.append(
            AnchorOption(
                option_id=oid,
                label=label,
                opening_scene_preview=preview,
                pacing_note=pacing,
                occurred_milestone_ids=occurred,
                excluded_milestone_ids=excluded,
                is_recommended=is_rec,
            )
        )

    if len(options) < 2:
        raise HardValidationFailed("开局锚点提案: 有效开局候选选项少于 2 个，请重试")
    if len(options) > 6:
        options = options[:6]

    # 根据 opening_style 偏好微调推荐锚点
    if opening_style in ("chronological", "chronological_from_zero"):
        # 顺叙优先推荐前置事件最少（最好是 0）的开局点
        zero_opts = [o for o in options if len(o.occurred_milestone_ids) == 0]
        chosen = zero_opts[0] if zero_opts else min(options, key=lambda o: len(o.occurred_milestone_ids))
        for o in options:
            o.is_recommended = (o.option_id == chosen.option_id)
    elif opening_style in ("in_medias_res", "crisis_in_medias_res"):
        # 危机切入优先推荐已有前置事件推进、直接切入冲突的开局点
        mid_opts = [o for o in options if len(o.occurred_milestone_ids) > 0]
        if mid_opts:
            chosen = mid_opts[0]
            for o in options:
                o.is_recommended = (o.option_id == chosen.option_id)

    if not any(o.is_recommended for o in options):
        options[0].is_recommended = True

    try:
        return OpeningAnchorProposal(story_milestones=milestones, anchor_options=options)
    except Exception as exc:
        raise HardValidationFailed(f"开局锚点提案: 自愈后 OpeningAnchorProposal 校验仍未通过: {exc}")


async def propose_opening_anchors(
    session: AsyncSession,
    project_id: str,
    *,
    kernel: Any,
    bible: Any,
    user_opening_preference: str | list[str] | None = None,
    opening_style: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """生成开局锚点提案（Step 3A）。"""
    # 若调用方未显式传 opening_style，从 projects 表读取
    resolved_style = opening_style
    if not resolved_style and project_id:
        try:
            from app.db.session import fetch_one
            p_row = await fetch_one(
                session,
                "SELECT opening_style FROM projects WHERE id = CAST(:pid AS UUID)",
                pid=project_id,
            )
            if p_row and p_row.get("opening_style"):
                resolved_style = str(p_row["opening_style"])
        except Exception:
            resolved_style = None

    system_prompt, user_prompt = build_anchor_proposal_prompt(
        kernel=kernel,
        bible=bible,
        user_opening_preference=user_opening_preference,
        opening_style=resolved_style,
    )

    response: GatewayResponse | None = await model_gateway.chat_completion(
        node="opening_anchor_proposal",
        task_name="设计开局锚点提案",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        user_id=user_id,
        prompt_template="opening_anchor_proposal",
        prompt_version="v2",
        temperature=0.7,
        max_tokens=16384,
        response_format={"type": "json_object"},
    )
    if not response:
        raise HardValidationFailed("开局锚点提案: 模型未返回任何响应，请点击重试")

    # 仅离线测试模式 (provider=fake) 允许采用手写测试桩
    if response.provider == "fake":
        proposal = _fallback_anchor_proposal(kernel, bible)
        source = "fallback"
    else:
        if not response.content and not response.parsed_json:
            raise HardValidationFailed("开局锚点提案: 模型返回为空，请点击重试")
        proposal = normalize_anchor_proposal(response.parsed_json or response.content, opening_style=resolved_style)
        source = "model"

    proposal_dict = proposal.model_dump(mode="json")
    rec_option = next(
        (o for o in proposal.anchor_options if o.is_recommended),
        proposal.anchor_options[0],
    )
    # 同时注入 opening_anchor 确保遗留断言和兼容调用无缝工作
    doc_dict = {
        **proposal_dict,
        "opening_anchor": {
            "relative_position": {
                "value": rec_option.label,
                "status": "proposed",
            },
            "description": {
                "value": rec_option.opening_scene_preview,
                "status": "proposed",
            },
        },
    }
    return {
        "proposal": proposal_dict,
        "document": doc_dict,
        "source": source,
        "problems": [],
    }


# ===========================================================================
# 兼容旧 Opening Conditions 接口与持久化（供遗留代码引用）
# ===========================================================================


async def compile_opening_conditions(
    *,
    kernel: Any,
    bible: Any,
    contract: Any = None,
    opening_preferences: list[str] | None = None,
    anchor_choice: str | None = None,
    session: AsyncSession,
    user_id: str | None = None,
    project_id: str = "",
) -> dict[str, Any]:
    """旧接口包装器：直接调用 propose_opening_anchors。"""
    return await propose_opening_anchors(
        session,
        project_id,
        kernel=kernel,
        bible=bible,
        user_opening_preference=opening_preferences,
        user_id=user_id,
    )


async def write_opening_conditions(
    session: AsyncSession,
    project_id: str,
    document: Any,
) -> dict[str, Any]:
    """落库开局条件/开局锚点至 projects.opening_conditions。"""
    if hasattr(document, "model_dump"):
        dumped = document.model_dump(mode="json")
    elif isinstance(document, dict):
        dumped = document
    else:
        dumped = {}

    await fetch_one(
        session,
        """
        UPDATE projects
        SET opening_conditions = CAST(:doc AS JSONB)
        WHERE id = CAST(:pid AS UUID)
        RETURNING id
        """,
        pid=project_id,
        doc=json.dumps(dumped, ensure_ascii=False),
    )
    return dumped


async def get_raw_opening_conditions(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    """原样取出 `projects.opening_conditions`，不做形态转换。

    `get_opening_conditions` 返回的是给界面看的**视图**：遇到提案形态
    （`anchor_options`）时它只挑一个 label 塞进 `view.anchor`，`document` 留空。
    想拿锚点去做提示词就不能走那条路——`document is None` 会让整段开局约束
    被静默跳过，提示词里既没有锚点也没有事件边界，作者看不出少了什么。
    """
    row = await fetch_one(
        session,
        "SELECT opening_conditions FROM projects WHERE id = CAST(:pid AS UUID)",
        pid=project_id,
    )
    raw = (row or {}).get("opening_conditions")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None
    return raw if isinstance(raw, dict) and raw else None


async def get_opening_conditions(
    session: AsyncSession, project_id: str
) -> OpeningConditionsView:
    row = await fetch_one(
        session,
        "SELECT opening_conditions FROM projects WHERE id = CAST(:pid AS UUID)",
        pid=project_id,
    )
    raw = (row or {}).get("opening_conditions")
    if not raw:
        return OpeningConditionsView()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return OpeningConditionsView()
    if not isinstance(raw, dict):
        return OpeningConditionsView()

    # 如果是新版提案
    if "anchor_options" in raw or "story_milestones" in raw:
        options = raw.get("anchor_options") or []
        rec = next((o.get("label") for o in options if o.get("is_recommended")), None)
        return OpeningConditionsView(
            anchor_confirmed=True,
            anchor=rec or (options[0].get("label") if options else None),
            unresolved_count=0,
        )

    try:
        doc = OpeningConditionsDocument.model_validate(raw)
        anchor_val = doc.opening_anchor.relative_position.value
        return OpeningConditionsView(
            document=doc,
            anchor_confirmed=doc.opening_anchor.relative_position.status == "confirmed",
            anchor=anchor_val,
            unresolved_count=len(doc.unresolved_items),
        )
    except Exception:
        return OpeningConditionsView()


def validate_document(raw: Any) -> tuple[Any, list[dict[str, str]]]:
    """兼容校验函数。"""
    if isinstance(raw, dict) and ("story_milestones" in raw or "anchor_options" in raw):
        try:
            proposal = normalize_anchor_proposal(raw)
            return proposal, []
        except Exception as e:
            return None, [{"field": "proposal", "issue": str(e)}]
    try:
        doc = OpeningConditionsDocument.model_validate(raw)
        return doc, []
    except Exception as e:
        return OpeningConditionsDocument(), [{"field": "document", "issue": str(e)}]


def enforce_anchor_confirmed(document: Any) -> str:
    """提取或校验已确认的锚点字符串。"""
    if hasattr(document, "anchor_options"):
        for opt in document.anchor_options:
            if opt.is_recommended:
                return opt.label
        return document.anchor_options[0].label if document.anchor_options else "默认开局"
    if isinstance(document, dict):
        opts = document.get("anchor_options") or []
        for opt in opts:
            if opt.get("is_recommended"):
                return opt.get("label") or "默认开局"
        if opts:
            return opts[0].get("label") or "默认开局"
        relative = ((document.get("opening_anchor") or {}).get("relative_position") or {}).get("value")
        if relative:
            return relative
    if isinstance(document, OpeningConditionsDocument):
        return document.opening_anchor.relative_position.value or "默认开局"
    return "默认开局"


def resolve_anchor(document: Any) -> dict[str, Any]:
    """取出「已锁定的那个开局锚点」：标签、开篇画面、已发生 / 未发生事件。

    `opening_conditions` 有两种落库形态，上游却都当同一个东西传：

    - **提案文档**：`story_milestones` + `anchor_options`，选中项靠 `is_recommended`
      标记，事件是 `occurred_milestone_ids` / `excluded_milestone_ids`；
    - **扁平文档**：`opening_anchor.relative_position.value` + 顶层 `excluded_events`。

    只读其中一种，另一种就会拿到空标签——扩写提示词里出现
    「已锁定开局锚点：（）」就是这么来的：库里存的是提案形态，代码却去读
    `opening_anchor.label`（这个键在任何形态里都不存在）。

    返回空字典表示「没有任何可用锚点」，调用方应据此跳过整段，而不是打印空括号。
    """
    doc = document
    if hasattr(doc, "model_dump"):
        doc = doc.model_dump(mode="json")
    if not isinstance(doc, dict) or not doc:
        return {}

    milestones = {
        str(m.get("milestone_id")).strip(): str(m.get("summary") or "").strip()
        for m in (doc.get("story_milestones") or [])
        if isinstance(m, dict) and m.get("milestone_id")
    }

    def _events(ids: Any) -> list[str]:
        out: list[str] = []
        for item in ids or []:
            key = str(item).strip()
            if not key:
                continue
            out.append(f"{key}：{milestones[key]}" if milestones.get(key) else key)
        return out

    options = [o for o in (doc.get("anchor_options") or []) if isinstance(o, dict)]
    anchor = doc.get("opening_anchor") if isinstance(doc.get("opening_anchor"), dict) else {}
    relative = ((anchor.get("relative_position") or {}).get("value")) or ""
    description = ((anchor.get("description") or {}).get("value")) or ""

    chosen = next((o for o in options if o.get("is_recommended")), None)
    if chosen is None and relative:
        chosen = next((o for o in options if o.get("label") == relative), None)
    if chosen is not None:
        return {
            "label": str(chosen.get("label") or relative or "").strip(),
            "preview": str(chosen.get("opening_scene_preview") or description or "").strip(),
            "occurred": _events(chosen.get("occurred_milestone_ids")),
            "excluded": _events(chosen.get("excluded_milestone_ids")),
        }

    # 扁平形态：没有选项列表，只有 opening_anchor 与顶层事件。
    excluded_flat: list[str] = []
    for item in doc.get("excluded_events") or []:
        text = item.get("event") if isinstance(item, dict) else item
        if text and str(text).strip():
            excluded_flat.append(str(text).strip())

    label = str(relative or "").strip()
    if not label and not description and not excluded_flat:
        return {}
    return {
        "label": label,
        "preview": str(description or "").strip(),
        "occurred": _events(doc.get("occurred_events")),
        "excluded": excluded_flat,
    }


def confirm_anchor(document: Any, anchor_label: str) -> Any:
    if hasattr(document, "anchor_options"):
        matched = False
        for opt in document.anchor_options:
            if opt.label == anchor_label or opt.option_id == anchor_label:
                opt.is_recommended = True
                matched = True
            else:
                opt.is_recommended = False
        if not matched and document.anchor_options:
            document.anchor_options[0].is_recommended = True
    elif isinstance(document, dict) and "anchor_options" in document:
        matched = False
        opts = document.get("anchor_options") or []
        for opt in opts:
            if opt.get("label") == anchor_label or opt.get("option_id") == anchor_label:
                opt["is_recommended"] = True
                matched = True
            else:
                opt["is_recommended"] = False
        if not matched and opts:
            opts[0]["is_recommended"] = True
    return document


