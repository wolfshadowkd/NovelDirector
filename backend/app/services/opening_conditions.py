"""开局镜头（OpeningProposal）—— 给出候选、存取选中的那一镜头。

第 3 步：以已确认的 Kernel 为不变底座，给出 3 个**节奏截然不同**的开局镜头。

设计要点（与 `schemas/opening_conditions.py` 的模块注释对应）：

* 一个镜头只写：切入时刻 / 第一画面（≤60 字）/ 这个节奏换来什么 / 要付什么代价。
* **不写人物、地点、规矩**——那些是 Bible 骨架的活；候选里写了，骨架就只能照抄或打脸。
* 主角不换人：镜头里就一个「主角」，名字留给 Bible。
* 变体轴自适应：创意宽泛就换场景，创意已限定场景就换切入时刻。

选定后由 `/onboarding/opening/pack` 一次性生成 Bible 骨架 + Genesis，
本模块只负责「给出候选」和「存取选中镜头」。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.db.session import fetch_one
from app.schemas.opening_conditions import (
    OpeningConditionsView,
    OpeningProposal,
    OpeningSelection,
    OpeningShot,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import prune_bible_for_prompt, render_block

logger = logging.getLogger("noveldirector.opening_conditions")

ARTIFACT_VERSION = "4.0"

# ===========================================================================
# 第 3 步：Prompts
# ===========================================================================

OPENING_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的开局设计师（Opening Designer）。

## 任务
根据已确认的 Story Kernel，设计 3 个**节奏截然不同**的开局镜头，供作者挑选「故事从第一秒让读者看到什么」。

## 只写镜头，不写设定
每个镜头只有四项：
1. 切入时刻：故事从哪一刻开始（如「一件坏事刚刚发生后第 3 分钟」「一场仪式进行到一半时」）。
2. 第一画面：读者睁眼看到的那一格，40 字以内。写得具体、可视，一句话能拍出来。
3. 节奏优势：这个切入换来什么（读者因此获得什么）。
4. 节奏代价：这个切入要付出什么（读者因此失去了什么）。

**严禁**输出人物档案、外貌、身份设定、地点介绍、势力、道具清单、世界规则、情节大纲或后续发展。
镜头里可以出现人与地，但只作为画面的一部分，一句带过；不许给配角起名、不许描写性格。
主角一律写作「主角」，不给他名字。

## 铁律（违者判定无效）
1. 只写 t=0：画面只描述故事正式开始那一瞬间；禁止「随后 / 接下来 / 之后 / 最终」这类推进句，禁止时间轴与里程碑编号。
2. 三个镜头必须**节奏不同**，而不是同一节奏换三个景：
   - 例如：冷开场（先给一个反常画面）/ 强冲突（第一秒就在麻烦里）/ 日常被打破（先给正常再撕裂）。
3. 同一个主角、同一套核心机制、同一语气；差异只落在「从哪一刻切入」和「怎么切入」。
4. 若作者创意**已经**限定场景，`variation_axis` 用 "position"，三个镜头共用同一个场面，只改变切入时刻与视角位置。
   若没有限定，`variation_axis` 用 "stage"，三个镜头落在三个不同的场景。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 `{`，尾字符为 `}`，禁止 Markdown 围栏或额外解释）：

{
  "variation_axis": "stage | position",
  "options": [
    {
      "option_id": "A | B | C",
      "when": "string（切入时刻，≤20 字）",
      "preview": "string（第一画面，≤40 字）",
      "pacing_gain": "string（节奏优势，≤40 字）",
      "pacing_cost": "string（节奏代价，≤40 字）",
      "is_recommended": "boolean（恰好有一项为 true）"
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

## 必须避开的镜头（上一次被否决，禁止重复同样的切入方式）
<avoid>
{{avoid_or_none}}
</avoid>

请输出 3 个节奏截然不同的开局镜头 JSON。
"""

MANUAL_SYSTEM_PROMPT = """\
你是商业网络小说创作系统的开局设计师（Opening Designer）。

## 任务
作者已经写了一句自己想要的开始。请把它整理成 **1 个开局镜头**，不要改写作者的意图，
也不要替作者加戏。

## 规则
1. 只写镜头四项：切入时刻 / 第一画面（≤40 字）/ 节奏优势 / 节奏代价。
2. **严禁**补写人物档案、外貌、身份、地点介绍、势力、道具清单、世界规则、后续情节。
3. 主角一律写作「主角」，不给他名字；作者原文里出现的人名原样保留。
4. 作者那句话本身就是画面时，直接压缩到 40 字以内，不要扩写成剧情。
5. 输出恰好 1 个 option，`variation_axis` 固定 "manual"，`is_recommended` 固定 true。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 `{`，尾字符为 `}`，禁止 Markdown 围栏或额外解释）：

{
  "variation_axis": "manual",
  "options": [
    {
      "option_id": "A",
      "when": "string",
      "preview": "string",
      "pacing_gain": "string",
      "pacing_cost": "string",
      "is_recommended": true
    }
  ]
}
"""

MANUAL_USER_PROMPT = """\
## Story Kernel
<story_kernel>
{{story_kernel_json}}
</story_kernel>

## 作者写下的开局
<manual_opening>
{{manual_opening}}
</manual_opening>

请把它整理成 1 个开局镜头 JSON。
"""

#: 开局节奏偏好。只影响三个候选的张力高低，不再决定「时间轴第几秒」。
OPENING_STYLE_LABELS: dict[str, str] = {
    "auto": "由系统根据题材判断：三个镜头覆盖冷开场、强冲突、日常被打破。",
    "chronological": "偏平缓：三个镜头都从更早的一刻切入，让读者先看见主角的日常。",
    "chronological_from_zero": "偏平缓：三个镜头都从更早的一刻切入，让读者先看见主角的日常。",
    "in_medias_res": "偏强冲突：三个镜头第一秒都站在麻烦正中，节奏差异在「麻烦的类型」。",
    "crisis_in_medias_res": "偏强冲突：三个镜头第一秒都站在麻烦正中，节奏差异在「麻烦的类型」。",
    "flashback": "偏悬念：三个镜头都先给一个说不通的画面，让读者先追问为什么。",
    "flashback_suspense": "偏悬念：三个镜头都先给一个说不通的画面，让读者先追问为什么。",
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
    """组装开局镜头的 system / user 提示词。"""
    if manual_opening and str(manual_opening).strip():
        user_text = MANUAL_USER_PROMPT.replace(
            "{{story_kernel_json}}", _ctx_block(kernel)
        ).replace("{{manual_opening}}", str(manual_opening).strip())
        return MANUAL_SYSTEM_PROMPT, user_text

    pref_parts: list[str] = []
    if opening_style and opening_style in OPENING_STYLE_LABELS:
        pref_parts.append(f"节奏偏好：{OPENING_STYLE_LABELS[opening_style]}")
    if isinstance(user_preference, list):
        pref_parts.extend([p.strip() for p in user_preference if p and p.strip()])
    elif user_preference and str(user_preference).strip():
        pref_parts.append(str(user_preference).strip())

    # Bible 只作为可选参考（新流程里第 3 步发生在骨架之前）。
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
            "\n".join(pref_parts) or "无特定偏好，按题材最抓人的三种切入方式设计。",
        )
        .replace("{{avoid_or_none}}", avoid_text or "无")
    )
    return OPENING_SYSTEM_PROMPT, user_text


def _fallback_opening_proposal(kernel: Any = None) -> OpeningProposal:
    """模型失败时的兜底：仍然给出 3 个节奏不同的镜头，作者可以改或重抽。"""

    def _shot(oid: str, when: str, preview: str, gain: str, cost: str) -> OpeningShot:
        return OpeningShot(
            option_id=oid,
            when=when,
            preview=preview,
            pacing_gain=gain,
            pacing_cost=cost,
            is_recommended=(oid == "A"),
        )

    return OpeningProposal(
        variation_axis="stage",
        options=[
            _shot(
                "A",
                "故事开始的第一刻",
                "主角睁开眼，发现自己身处一个完全陌生的地方。",
                "第一句就抛出反常，读者立刻想知道这是哪。",
                "读者还不认识主角，共情要从零建立。",
            ),
            _shot(
                "B",
                "麻烦已经压到面前时",
                "主角被一声巨响惊醒，眼前的东西正朝他砸下来。",
                "第一秒就在危险里，紧张感直接拉满。",
                "读者只看见逃命，看不到主角是谁。",
            ),
            _shot(
                "C",
                "平静被打破的前一刻",
                "主角正在处理一件再普通不过的日常小事。",
                "先从日常起步，读者容易代入主角。",
                "开头偏慢，前三章必须尽快给出第一个钩子。",
            ),
        ],
    )


def _clean_text(value: Any, limit: int, default: str = "") -> str:
    text = str(value or "").strip()
    if not text or text.lower() in {"none", "null", "string"}:
        return default
    return text[:limit]


def _clean_short(value: Any, limit: int, default: str = "") -> str:
    """镜头字段是短句：超长直接截到句读处，而不是硬切半个词。"""
    text = _clean_text(value, limit * 2, default)
    if len(text) <= limit:
        return text
    head = text[:limit]
    for sep in ("。", "；", "，", "、", "！", "？"):
        idx = head.rfind(sep)
        if idx >= limit // 2:
            return head[: idx + 1]
    return head.rstrip("，、 ；") + "…"


def _coerce_option(raw: Any, index: int) -> OpeningShot | None:
    if not isinstance(raw, dict):
        return None
    preview = _clean_short(
        raw.get("preview") or raw.get("opening_scene_preview") or raw.get("label"),
        60,
    )
    if not preview:
        return None
    return OpeningShot(
        option_id=_clean_text(raw.get("option_id"), 8, chr(ord("A") + index)).upper(),
        when=_clean_short(raw.get("when") or raw.get("moment"), 40),
        preview=preview,
        pacing_gain=_clean_short(
            raw.get("pacing_gain") or raw.get("pacing_advantage"), 80
        ),
        pacing_cost=_clean_short(raw.get("pacing_cost") or raw.get("pacing_tradeoff"), 80),
        is_recommended=bool(raw.get("is_recommended")),
    )


def normalize_opening_proposal(
    raw_payload: Any, *, manual: bool = False
) -> OpeningProposal:
    """清洗与校验模型产出的开局镜头。

    宁可自愈也不整体报废：三个镜头里坏掉一个，仍然把另外两个交给作者，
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
            raise HardValidationFailed("开局镜头: 模型返回内容不是合法 JSON，请点击重试")

    if not isinstance(parsed, dict):
        raise HardValidationFailed("开局镜头: 模型返回内容不是 JSON 对象，请点击重试")

    raw_options = parsed.get("options")
    if isinstance(raw_options, dict):
        raw_options = [raw_options]
    if not isinstance(raw_options, list):
        raise HardValidationFailed("开局镜头: 缺少 options 列表，请点击重试")

    options = [
        opt
        for idx, item in enumerate(raw_options[:4])
        if (opt := _coerce_option(item, idx)) is not None
    ]
    if not options:
        raise HardValidationFailed("开局镜头: 没有一个可用的镜头，请点击重试")

    # option_id 去重：模型偶尔三个都写 A。
    seen: set[str] = set()
    for idx, opt in enumerate(options):
        if not opt.option_id or opt.option_id in seen:
            opt.option_id = chr(ord("A") + idx)
        seen.add(opt.option_id)

    if manual:
        options = options[:1]
        options[0].is_recommended = True
        return OpeningProposal(variation_axis="manual", options=options)

    # 推荐位：恰好一个。模型给了多个就保留第一个，一个都没给就默认第一个。
    recommended = [opt for opt in options if opt.is_recommended]
    if not recommended:
        options[0].is_recommended = True
    else:
        for opt in options:
            opt.is_recommended = opt is recommended[0]

    declared = str(parsed.get("variation_axis") or "").strip()
    if declared not in {"stage", "position"}:
        declared = "stage"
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
    """给出 3 个节奏不同的开局镜头（或把作者那一句整理成 1 个镜头）。**不落库**。"""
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
        task_name="设计开局切入点" if not is_manual else "整理自定义切入点",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        user_id=user_id,
        prompt_template="opening_options",
        prompt_version="v4",
        temperature=0.85,
        max_tokens=2048,
        response_format={"type": "json_object"},
    )
    if not response:
        raise HardValidationFailed("开局镜头: 模型未返回任何响应，请点击重试")

    if response.provider == "fake":
        proposal = _fallback_opening_proposal(kernel)
        if is_manual:
            proposal = normalize_opening_proposal(
                proposal.model_dump(mode="json"), manual=True
            )
        source = "fallback"
    else:
        if not response.content and not response.parsed_json:
            raise HardValidationFailed("开局镜头: 模型返回为空，请点击重试")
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
# 选中镜头的存取
# ===========================================================================


def resolve_opening_option(document: Any) -> dict[str, Any]:
    """取出「作者选中的那个开局镜头」。返回空字典表示还没选开局。

    下游（Bible 骨架、扩写提示词、章节规划）只认这一份。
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

    return {
        "option_id": str(chosen.get("option_id") or "").strip(),
        "when": str(chosen.get("when") or "").strip(),
        "preview": str(chosen.get("preview") or "").strip(),
        "pacing_gain": str(chosen.get("pacing_gain") or "").strip(),
        "pacing_cost": str(chosen.get("pacing_cost") or "").strip(),
        "manual_opening": str(doc.get("manual_opening") or "").strip(),
    }


def render_opening_shot(shot: dict[str, Any]) -> str:
    """把选中的开局镜头渲染成给模型读的文本块。下游提示词共用这一份。"""
    if not isinstance(shot, dict) or not shot:
        return "- （没有开局镜头：按 Kernel 自行判断第一幕，但只写故事开始那一刻）"

    lines: list[str] = []
    when = str(shot.get("when") or "").strip()
    preview = str(shot.get("preview") or "").strip()
    if when:
        lines.append(f"- 切入时刻：{when}")
    if preview:
        lines.append(f"- 第一画面：{preview}")
    gain = str(shot.get("pacing_gain") or "").strip()
    cost = str(shot.get("pacing_cost") or "").strip()
    if gain:
        lines.append(f"- 这个切入想换来的效果：{gain}")
    if cost:
        lines.append(f"- 这个切入要付出的代价：{cost}")
    manual = str(shot.get("manual_opening") or "").strip()
    if manual:
        lines.append(f"- 作者原话：{manual}")

    lines.append(
        "- 边界：第一幕必须真的从这一刻、这一格画面起势；画面里出现的人与地，"
        "请你给正式名字与身份；画面里没有的东西，此刻一律还没发生。"
    )
    return "\n".join(lines)


def validate_selection(raw: Any) -> tuple[OpeningSelection, list[dict[str, str]]]:
    """把落库/前端回传的选择收敛成合法结构。永不抛错。"""
    try:
        selection = OpeningSelection.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        return OpeningSelection(), [{"field": "selection", "issue": str(exc)}]

    problems: list[dict[str, str]] = []
    if not selection.options:
        problems.append({"field": "options", "issue": "没有任何开局镜头"})
    elif not selection.chosen_option_id:
        selection.chosen_option_id = selection.options[0].option_id
    elif selection.chosen() is None:
        selection.chosen_option_id = selection.options[0].option_id
    return selection, problems


# ===========================================================================
# 落库与读取
# ===========================================================================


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
