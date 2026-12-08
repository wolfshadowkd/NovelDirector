"""开局 t=0 提案与选择（OpeningProposal）。

Step 2A：以已确认的 Kernel 为不变底座，给出 3 个**平行**的 t=0 初始局面。

设计要点（与 `schemas/opening_conditions.py` 的模块注释对应）：

* 没有时间轴。作者选的是「先写哪场戏」，不是「故事时间轴的第几秒」。
* 「哪些事还没发生」靠每张卡上的 `scope` 闭合声明，而不是枚举未来事件。
* 主角不换人、不换名：卡里只出现「主角」，名字留给 Bible 阶段。
* 变体轴自适应：创意宽泛就换舞台，创意已限定舞台就换主角处境。

选定后由 `/onboarding/opening/pack` 一次性生成 Bible 骨架 + Genesis，
本模块只负责「给出候选」和「存取选中卡」。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.db.session import fetch_one
from app.schemas.opening_conditions import (
    DEFAULT_T0_SCOPE,
    OpeningConditionsView,
    OpeningOption,
    OpeningProposal,
    OpeningSelection,
    T0Character,
    T0Protagonist,
    T0Stage,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import prune_bible_for_prompt, render_block

logger = logging.getLogger("noveldirector.opening_conditions")

ARTIFACT_VERSION = "3.0"

# ===========================================================================
# Step 2A: Prompts
# ===========================================================================

OPENING_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的开局设计师（Opening Designer）。

## 任务
根据已确认的 Story Kernel，设计 3 个**平行**的 t=0 初始局面，供作者挑选第一幕。
它们不是同一条时间轴上的前中后三个切点，而是**同一个主角、同一套核心机制**下的三个「第 1 秒」。

## 铁律（违者判定无效）
1. 只写 t=0：
   - 只描述故事正式开始那一瞬间的画面、在场的人、眼前正在发生的第一个冲突。
   - 严禁写后续情节，严禁出现「随后 / 接下来 / 不久之后 / 最终」这类推进句。
   - 严禁排事件时间轴，严禁出现 M1 / M2 / 里程碑之类的编号。
   - 卡外的人、物、信息一律视为不存在或未发生（由 scope 字段声明）。
2. 主角不换人、不换名：
   - 三张卡的主角是**同一个人**：身份取 protagonist_core.role，核心目标取 protagonist_core.primary_goal。
   - **严禁给主角起名字**，一律用「主角」指代。名字要到 Bible 阶段才定。
   - 三张卡可以改变主角此刻的处境、手里的东西、知道的信息，但不能改变他是谁。
3. 核心机制与语气不变：
   - 三张卡共用 Kernel 的 narrative_engine.core_mechanism 与 narrative_tone。
   - 变的是舞台和第一冲突，不是金手指的运作方式。
4. 配角名字只能沿用已有名字：
   - 若 Kernel 的 creative_boundaries.must_preserve 或 story_premise 里出现了具体人名，必须原样沿用。
   - 需要新配角时，一张卡最多新增 1 个，且必须服务于眼前的冲突。
5. 变体轴（variation_axis）自适应：
   - 若作者创意**没有**限定舞台（如「惊悚幽默异世界」）→ variation_axis = "stage"，三张卡落在三个不同舞台，第一冲突的类型也要不同。
   - 若作者创意**已经**限定舞台（如「必须开局在诡村」）→ variation_axis = "position"，三张卡共用同一个 stage.location，只改变主角的初始处境与关系位置（局外闯入 / 危险身份 / 搭档背锅 之类）。
   - 判定依据：Kernel 的 story_premise、creative_boundaries.must_preserve、以及作者的开局偏好里，是否出现明确的地点 / 时代 / 场景限定。
6. 三张卡必须真正可比：
   - 同一主角、同一核心机制、同一语气；差异只落在 variation_axis 指定的那一个维度上。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 `{`，尾字符为 `}`，禁止 Markdown 围栏或额外解释）：

{
  "variation_axis": "stage | position",
  "options": [
    {
      "option_id": "A | B | C",
      "label": "string（20字以内，用本作具体场景定位这张卡）",
      "stage": {
        "location": "string（具象地名，如「维多利亚活体鬼宅·门厅」）",
        "era": "string（时代/世界层）",
        "local_rules": ["string（这个舞台此刻正在生效的局部规矩，2~3 条）"]
      },
      "protagonist": {
        "position": "string（主角此刻在哪、以什么身份出现）",
        "condition": "string（身体/心理/处境状态）",
        "holding": ["string（手里/身上有什么）"],
        "knows": ["string（此刻已经知道的事实，不含谜底）"]
      },
      "on_stage": [
        {
          "name": "string（配角名，只能沿用已有名字）",
          "position": "string",
          "condition": "string",
          "holding": ["string"]
        }
      ],
      "immediate_pressure": "string（此刻正在逼近的压力/倒计时）",
      "first_conflict": "string（眼前正在发生的第一个冲突）",
      "is_recommended": "boolean（恰好有一项为 true）",
      "scope": "string（固定为：本卡即 t=0 的全部事实；卡外的人、物、信息一律视为不存在或未发生。）"
    }
  ]
}
"""

OPENING_USER_PROMPT = """\
## Story Kernel
<story_kernel>
{{story_kernel_json}}
</story_kernel>

## 作者的开局偏好
<author_preference>
{{author_preference_or_none}}
</author_preference>

## 必须避开的舞台 / 冲突模式（上一次被否决，禁止重复）
<avoid>
{{avoid_or_none}}
</avoid>

请输出 3 个平行的 t=0 初始局面 JSON。
"""

MANUAL_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的开局设计师（Opening Designer）。

## 任务
作者已经写好了自己想要的开局。请把它**忠实地**实例化成 1 张 t=0 卡，不要改写作者的意图，
也不要替作者加戏。

## 铁律
1. 只写 t=0：只描述作者那段文字里已经成立的画面、在场的人、眼前的第一个冲突。
   严禁续写后续，严禁出现「随后 / 接下来 / 之后」这类推进句，严禁时间轴与里程碑编号。
2. **严禁给主角起名字**，一律用「主角」指代；作者文字里出现的配角名必须原样保留。
3. 作者没写到的细节可以补足到「能演」的程度，但不得改变舞台、主角身份与冲突方向。
4. 输出恰好 1 个 option，is_recommended 固定为 true。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 `{`，尾字符为 `}`，禁止 Markdown 围栏或额外解释）：

{
  "variation_axis": "manual",
  "options": [
    {
      "option_id": "A",
      "label": "string（20字以内）",
      "stage": {"location": "string", "era": "string", "local_rules": ["string"]},
      "protagonist": {
        "position": "string",
        "condition": "string",
        "holding": ["string"],
        "knows": ["string"]
      },
      "on_stage": [
        {"name": "string", "position": "string", "condition": "string", "holding": ["string"]}
      ],
      "immediate_pressure": "string",
      "first_conflict": "string",
      "is_recommended": true,
      "scope": "string（固定为：本卡即 t=0 的全部事实；卡外的人、物、信息一律视为不存在或未发生。）"
    }
  ]
}
"""

MANUAL_USER_PROMPT = """\
## Story Kernel
<story_kernel>
{{story_kernel_json}}
</story_kernel>

## 作者手写的开局
<manual_opening>
{{manual_opening}}
</manual_opening>

请把它实例化成 1 张 t=0 卡 JSON。
"""

#: 开局强度偏好。旧版讲的是「时间轴切在第几秒」，现在只影响第一幕的张力高低。
OPENING_STYLE_LABELS: dict[str, str] = {
    "auto": "由系统根据题材判断",
    "chronological": "平缓入场：先把主角的日常与处境演出来，冲突在场景里慢慢收紧",
    "chronological_from_zero": "平缓入场：先把主角的日常与处境演出来，冲突在场景里慢慢收紧",
    "in_medias_res": "强冲突入场：开局第一秒就站在麻烦正中，主角必须立刻反应",
    "crisis_in_medias_res": "强冲突入场：开局第一秒就站在麻烦正中，主角必须立刻反应",
    "flashback": "悬念入场：开局先给一个反常的画面，让读者立刻想知道前因",
    "flashback_suspense": "悬念入场：开局先给一个反常的画面，让读者立刻想知道为什么",
}


def _ctx_block(value: Any) -> str:
    """紧凑 DSL（不再是缩进 JSON）。见 `services/prompt_format.py`。"""
    return render_block(value)


def build_opening_prompt(
    *,
    kernel: Any,
    bible: Any = None,
    user_preference: str | list[str] | None = None,
    opening_style: str | None = None,
    avoid: list[str] | None = None,
    manual_opening: str | None = None,
) -> tuple[str, str]:
    """组装开局提案的 system / user 提示词。"""
    if manual_opening and str(manual_opening).strip():
        user_text = MANUAL_USER_PROMPT.replace(
            "{{story_kernel_json}}", _ctx_block(kernel)
        ).replace("{{manual_opening}}", str(manual_opening).strip())
        return MANUAL_SYSTEM_PROMPT, user_text

    pref_parts: list[str] = []
    if opening_style and opening_style in OPENING_STYLE_LABELS:
        pref_parts.append(f"开局强度偏好：{OPENING_STYLE_LABELS[opening_style]}")
    if isinstance(user_preference, list):
        pref_parts.extend([p.strip() for p in user_preference if p and p.strip()])
    elif user_preference and str(user_preference).strip():
        pref_parts.append(str(user_preference).strip())

    # Bible 只作为可选参考（新流程里 2A 通常发生在骨架之前）。
    if bible:
        pref_parts.append(
            "可参考的既有设定（若与 Kernel 冲突以 Kernel 为准）：\n"
            + _ctx_block(prune_bible_for_prompt(bible))
        )

    avoid_text = "\n".join(f"- {item}" for item in (avoid or []) if str(item).strip())

    user_text = (
        OPENING_USER_PROMPT.replace("{{story_kernel_json}}", _ctx_block(kernel))
        .replace(
            "{{author_preference_or_none}}",
            "\n".join(pref_parts) or "无特定偏好，按题材最抓人的第一幕设计。",
        )
        .replace("{{avoid_or_none}}", avoid_text or "无")
    )
    return OPENING_SYSTEM_PROMPT, user_text


def _fallback_opening_proposal(kernel: Any = None) -> OpeningProposal:
    """模型失败时的兜底：仍然给出 3 张结构完整的卡，作者可以改或重抽。"""
    core = (kernel or {}).get("protagonist_core") if isinstance(kernel, dict) else {}
    role = str((core or {}).get("role") or "主角").strip()
    goal = str((core or {}).get("primary_goal") or "活下去").strip()
    premise = str((kernel or {}).get("story_premise") or "故事开场").strip()

    def _card(oid: str, label: str, place: str, pressure: str, conflict: str) -> OpeningOption:
        return OpeningOption(
            option_id=oid,
            label=label,
            stage=T0Stage(location=place, era="", local_rules=[]),
            protagonist=T0Protagonist(
                position=f"{role}，刚进入{place}",
                condition="尚未弄清处境",
                holding=[],
                knows=[f"自己的目标：{goal}"],
            ),
            on_stage=[],
            immediate_pressure=pressure,
            first_conflict=conflict,
            is_recommended=(oid == "A"),
            scope=DEFAULT_T0_SCOPE,
        )

    return OpeningProposal(
        variation_axis="stage",
        options=[
            _card("A", "平缓入场", "初始据点", premise[:40] or "麻烦正在靠近", "主角先察觉到不对"),
            _card("B", "强冲突入场", "冲突现场", "麻烦已经压到面前", "主角必须立刻做出反应"),
            _card("C", "悬念入场", "反常场景", "一个说不通的现象", "主角发现自己解释不了眼前的事"),
        ],
    )


def _clean_text(value: Any, limit: int, default: str = "") -> str:
    text = str(value or "").strip()
    if not text or text.lower() in {"none", "null", "string"}:
        return default
    return text[:limit]


def _clean_list(value: Any, limit: int, item_limit: int = 60) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        text = _clean_text(item, item_limit)
        if text:
            out.append(text)
    return out


def _coerce_option(raw: Any, index: int) -> OpeningOption | None:
    if not isinstance(raw, dict):
        return None
    stage_raw = raw.get("stage") if isinstance(raw.get("stage"), dict) else {}
    protagonist_raw = (
        raw.get("protagonist") if isinstance(raw.get("protagonist"), dict) else {}
    )
    location = _clean_text(stage_raw.get("location") or raw.get("location"), 60)
    if not location:
        return None

    on_stage: list[T0Character] = []
    for item in (raw.get("on_stage") or [])[:6]:
        if not isinstance(item, dict):
            continue
        name = _clean_text(item.get("name"), 40)
        if not name:
            continue
        on_stage.append(
            T0Character(
                name=name,
                position=_clean_text(item.get("position"), 120),
                condition=_clean_text(item.get("condition"), 120),
                holding=_clean_list(item.get("holding"), 6, 40),
            )
        )

    return OpeningOption(
        option_id=_clean_text(raw.get("option_id"), 8, chr(ord("A") + index)).upper(),
        label=_clean_text(raw.get("label"), 40, f"开局方案 {chr(ord('A') + index)}"),
        stage=T0Stage(
            location=location,
            era=_clean_text(stage_raw.get("era"), 40),
            local_rules=_clean_list(stage_raw.get("local_rules"), 4, 60),
        ),
        protagonist=T0Protagonist(
            position=_clean_text(protagonist_raw.get("position"), 120),
            condition=_clean_text(protagonist_raw.get("condition"), 120),
            holding=_clean_list(protagonist_raw.get("holding"), 6, 40),
            knows=_clean_list(protagonist_raw.get("knows"), 6, 80),
        ),
        on_stage=on_stage,
        immediate_pressure=_clean_text(raw.get("immediate_pressure"), 160),
        first_conflict=_clean_text(raw.get("first_conflict"), 200),
        is_recommended=bool(raw.get("is_recommended")),
        scope=_clean_text(raw.get("scope"), 200, DEFAULT_T0_SCOPE),
    )


def normalize_opening_proposal(
    raw_payload: Any, *, manual: bool = False
) -> OpeningProposal:
    """清洗与校验模型产出的开局提案。

    宁可自愈也不整体报废：三张卡里坏掉一张，仍然把另外两张交给作者，
    比「重试一次再说」有用得多。
    """
    parsed = raw_payload
    if isinstance(parsed, str):
        text = parsed.strip()
        if "```json" in text:
            text = text.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in text:
            text = text.split("```", 1)[1].split("```", 1)[0].strip()
        first, last = text.find("{"), text.rfind("}")
        if first != -1 and last > first:
            text = text[first : last + 1]
        try:
            parsed = json.loads(text)
        except Exception:
            raise HardValidationFailed("开局提案: 模型返回内容不是合法 JSON，请点击重试")

    if not isinstance(parsed, dict):
        raise HardValidationFailed("开局提案: 模型返回内容不是 JSON 对象，请点击重试")

    raw_options = parsed.get("options")
    if isinstance(raw_options, dict):
        raw_options = [raw_options]
    if not isinstance(raw_options, list):
        raise HardValidationFailed("开局提案: 缺少 options 列表，请点击重试")

    options = [
        opt
        for idx, item in enumerate(raw_options[:4])
        if (opt := _coerce_option(item, idx)) is not None
    ]
    if not options:
        raise HardValidationFailed("开局提案: 没有一张可用的 t=0 卡，请点击重试")

    # option_id 去重：模型偶尔三张都写 A。
    seen: set[str] = set()
    for idx, opt in enumerate(options):
        if not opt.option_id or opt.option_id in seen:
            opt.option_id = chr(ord("A") + idx)
        seen.add(opt.option_id)

    if manual:
        options = options[:1]
        options[0].is_recommended = True
        return OpeningProposal(variation_axis="manual", options=options)

    # 推荐位：恰好一个。模型给了多个就保留第一个，一个都没给就默认第一张。
    recommended = [opt for opt in options if opt.is_recommended]
    if not recommended:
        options[0].is_recommended = True
    else:
        for opt in options:
            opt.is_recommended = opt is recommended[0]

    declared = str(parsed.get("variation_axis") or "").strip()
    locations = [opt.stage.location.strip() for opt in options]
    if declared == "position" and len(set(locations)) != 1:
        # 模型嘴上说「同舞台」，实际给了不同舞台 → 按数据说话。
        declared = "stage"
    elif declared == "stage" and len(set(locations)) != len(locations):
        declared = "position"
    if declared not in {"stage", "position"}:
        declared = "stage" if len(set(locations)) == len(locations) else "position"

    return OpeningProposal(variation_axis=declared, options=options)  # type: ignore[arg-type]


async def _load_opening_style(session: AsyncSession | None, project_id: str) -> str | None:
    if session is None or not project_id:
        return None
    try:
        row = await fetch_one(
            session,
            "SELECT opening_style FROM projects WHERE id = CAST(:pid AS UUID)",
            pid=project_id,
        )
    except Exception:  # noqa: BLE001
        return None
    return str((row or {}).get("opening_style") or "") or None


async def propose_opening_options(
    session: AsyncSession | None,
    project_id: str = "",
    *,
    kernel: Any,
    bible: Any = None,
    user_preference: str | list[str] | None = None,
    opening_style: str | None = None,
    avoid: list[str] | None = None,
    manual_opening: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """生成 3 个平行 t=0 候选（或把作者手写的开局实例化成 1 张卡）。**不落库**。"""
    is_manual = bool(manual_opening and str(manual_opening).strip())
    resolved_style = opening_style or await _load_opening_style(session, project_id)

    system_prompt, user_prompt = build_opening_prompt(
        kernel=kernel,
        bible=bible,
        user_preference=user_preference,
        opening_style=resolved_style,
        avoid=avoid,
        manual_opening=manual_opening,
    )

    response: GatewayResponse | None = await model_gateway.chat_completion(
        node="opening_options",
        task_name="设计开局候选" if not is_manual else "实例化作者的开局",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        user_id=user_id,
        prompt_template="opening_options",
        prompt_version="v3",
        temperature=0.8,
        max_tokens=8192,
        response_format={"type": "json_object"},
    )
    if not response:
        raise HardValidationFailed("开局提案: 模型未返回任何响应，请点击重试")

    if response.provider == "fake":
        proposal = _fallback_opening_proposal(kernel)
        if is_manual:
            proposal = normalize_opening_proposal(
                proposal.model_dump(mode="json"), manual=True
            )
        source = "fallback"
    else:
        if not response.content and not response.parsed_json:
            raise HardValidationFailed("开局提案: 模型返回为空，请点击重试")
        proposal = normalize_opening_proposal(
            response.parsed_json or response.content, manual=is_manual
        )
        source = "model"

    return {
        "proposal": proposal.model_dump(mode="json"),
        "source": source,
        "problems": [],
    }


# ===========================================================================
# 选中卡的存取
# ===========================================================================


def resolve_opening_option(document: Any) -> dict[str, Any]:
    """取出「作者选中的那张 t=0 卡」。返回空字典表示没有可用开局。

    下游（扩写提示词、章节规划）只认这一份：卡外的人、物、信息一律视为不存在。
    """
    doc = document
    if hasattr(doc, "model_dump"):
        doc = doc.model_dump(mode="json")
    if not isinstance(doc, dict) or not doc:
        return {}

    options = [o for o in (doc.get("options") or []) if isinstance(o, dict)]
    if not options:
        return {}

    chosen_id = str(doc.get("chosen_option_id") or "").strip()
    chosen = next((o for o in options if o.get("option_id") == chosen_id), None)
    if chosen is None:
        chosen = next((o for o in options if o.get("is_recommended")), None)
    if chosen is None:
        chosen = options[0]

    stage = chosen.get("stage") if isinstance(chosen.get("stage"), dict) else {}
    protagonist = (
        chosen.get("protagonist") if isinstance(chosen.get("protagonist"), dict) else {}
    )
    return {
        "option_id": str(chosen.get("option_id") or "").strip(),
        "label": str(chosen.get("label") or "").strip(),
        "stage": stage,
        "protagonist": protagonist,
        "on_stage": [c for c in (chosen.get("on_stage") or []) if isinstance(c, dict)],
        "immediate_pressure": str(chosen.get("immediate_pressure") or "").strip(),
        "first_conflict": str(chosen.get("first_conflict") or "").strip(),
        "scope": str(chosen.get("scope") or DEFAULT_T0_SCOPE).strip(),
    }


def render_opening_card(card: dict[str, Any]) -> str:
    """把一张 t=0 卡渲染成给模型读的文本块。下游提示词共用这一份。"""
    if not isinstance(card, dict) or not card:
        return "- （没有开局卡：按 Kernel 自行判断第一幕，但只写 t=0 这一刻）"

    stage = card.get("stage") if isinstance(card.get("stage"), dict) else {}
    protagonist = card.get("protagonist") if isinstance(card.get("protagonist"), dict) else {}
    lines: list[str] = []

    label = str(card.get("label") or "").strip()
    if label:
        lines.append(f"- 开局卡：「{label}」")
    location = str(stage.get("location") or "").strip()
    if location:
        era = str(stage.get("era") or "").strip()
        lines.append(f"- 舞台：{location}" + (f"（{era}）" if era else ""))
    rules = [str(r).strip() for r in (stage.get("local_rules") or []) if str(r).strip()]
    if rules:
        lines.append("- 此刻生效的局部规矩：\n" + "\n".join(f"  - {r}" for r in rules))

    def _protagonist_line() -> str:
        parts = [
            str(protagonist.get(k) or "").strip()
            for k in ("position", "condition")
            if str(protagonist.get(k) or "").strip()
        ]
        holding = [str(h).strip() for h in (protagonist.get("holding") or []) if str(h).strip()]
        knows = [str(k).strip() for k in (protagonist.get("knows") or []) if str(k).strip()]
        text = "- 主角此刻：" + ("；".join(parts) or "在场")
        if holding:
            text += "。手里/身上：" + "、".join(holding)
        if knows:
            text += "。已知：" + "；".join(knows)
        return text

    lines.append(_protagonist_line())

    on_stage = [c for c in (card.get("on_stage") or []) if isinstance(c, dict)]
    if on_stage:
        bullets: list[str] = []
        for char in on_stage:
            name = str(char.get("name") or "").strip()
            if not name:
                continue
            detail = "；".join(
                str(char.get(k) or "").strip()
                for k in ("position", "condition")
                if str(char.get(k) or "").strip()
            )
            bullets.append(f"  - {name}" + (f"：{detail}" if detail else ""))
        if bullets:
            lines.append("- 此刻在场（必须出现在 character_states 且为 active_on_stage）：\n" + "\n".join(bullets))

    pressure = str(card.get("immediate_pressure") or "").strip()
    if pressure:
        lines.append(f"- 正在逼近的压力：{pressure}")
    conflict = str(card.get("first_conflict") or "").strip()
    if conflict:
        lines.append(f"- 眼前的第一个冲突：{conflict}")

    scope = str(card.get("scope") or DEFAULT_T0_SCOPE).strip()
    if scope:
        lines.append(f"- 边界声明：{scope}")
    return "\n".join(lines)


def validate_selection(raw: Any) -> tuple[OpeningSelection, list[dict[str, str]]]:
    """把落库/前端回传的选择收敛成合法结构。永不抛错。"""
    try:
        selection = OpeningSelection.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        return OpeningSelection(), [{"field": "selection", "issue": str(exc)}]

    problems: list[dict[str, str]] = []
    if not selection.options:
        problems.append({"field": "options", "issue": "没有任何开局候选"})
    elif not selection.chosen_option_id:
        selection.chosen_option_id = selection.options[0].option_id
    elif selection.chosen() is None:
        selection.chosen_option_id = selection.options[0].option_id
    return selection, problems


async def write_selection(
    session: AsyncSession, project_id: str, selection: Any
) -> dict[str, Any]:
    """把选中的开局写进 `projects.opening_conditions`（调用方负责事务）。"""
    if hasattr(selection, "model_dump"):
        dumped = selection.model_dump(mode="json")
    elif isinstance(selection, dict):
        dumped = dict(selection)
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
    """原样取出 `projects.opening_conditions`，不做形态转换。"""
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


async def get_selection(
    session: AsyncSession, project_id: str
) -> OpeningSelection | None:
    raw = await get_raw_opening_conditions(session, project_id)
    if not raw:
        return None
    selection, _ = validate_selection(raw)
    return selection if selection.options else None


async def get_opening_conditions(
    session: AsyncSession, project_id: str
) -> OpeningConditionsView:
    selection = await get_selection(session, project_id)
    if selection is None:
        return OpeningConditionsView()
    return OpeningConditionsView(
        selection=selection,
        chosen=selection.chosen(),
        confirmed=selection.confirmed,
    )
