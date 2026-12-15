"""卷级升级阶梯的生成（Volume Ladder v2）。

定位：架构（全书 + 1 条当前幕 + 3~4 条升级层级）与导演台（一章一现场排）之间
的那一层。它只回答三个问题：

1. 全书分几阶，每阶换到什么舞台（`arena`）；
2. 每阶要把故事推到哪、跟谁对抗（`goal` / `central_conflict`）；
3. 什么**状态**算走完这一阶（`exit_criteria`），以及软章数预算。

**刻意不做的事**：不分配幕（`story_arcs` 归架构与导演台）、不写章号区间、
不预排章节骨架、不写场景与台词。这三件事在 v1 里都做过，实测全部无效——
运行时没人读，作者却以为已经排到了第 30 章。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.schemas.volume_plan import (
    VolumeBudget,
    VolumePlanDocument,
    VolumePlanItem,
)
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.volume_plan")


VOLUME_PLAN_SYSTEM_PROMPT = """你是商业网文的结构规划师。你的任务不是写故事，而是给故事搭**升级阶梯**。

## 你只输出三样东西
1. 全书分几阶（3~5 阶），每阶：工作卷名 / 舞台与焦点 / 战略目标 / 核心冲突 / 收束状态；
2. 每阶的**毕业条件**（2~3 条，状态级）与软章数预算；
3. 必要时给作者一句设计取舍说明。

## 卷是什么
卷是**容器**，不是章节清单。你不需要知道这一卷会装几个幕、写多少章——那要等故事真的写下去才知道。
你只需要保证：每一阶都比上一阶换了更大的舞台、更高的对手层级、更重的代价。

## 硬约束
- **禁止写具体情节**：不写场景、不写对话、不写 beat、不写「第 X 章主角在 A 地点遇到 B」。
- **禁止写章号**：不写「第 1-30 章」「本卷 40 章」。只允许 `soft_chapter_budget` 给一个区间。
- **禁止分配幕**：不要输出 arc_ids、不要写「本卷包含哪几幕」。幕由架构给阶梯、由导演台在幕间抬上来。
- **禁止预排章节**：不要输出章节骨架。下一章由导演台按上一章的真实结局现场排。
- `exit_criteria` 必须是**状态**，不是事件清单：
  正例「某方既有的压迫结构被打破，或主角彻底脱离该结构」；
  反例「第 30 章主角摧毁某个关键目标」（写了章号与具体动作）。
- 毕业条件要能被「看当前局面」判断，不要写成需要读完几十章才知道的抽象标准。
- 阶数要和体量匹配：短篇 1 阶，中短篇 1~2 阶，中长篇 2~4 阶，长篇 4~6 阶。
  宁可少分，不要为了凑数把一阶拆成两阶。
- **每阶的 goal 只覆盖本阶的事**。全书结局、终极真相不得写进第一阶目标——
  那会让第一阶读完就没得写了。
- 不得与已确认的架构矛盾：舞台与对手层级必须能承接架构里的升级层级（story_arcs）。

## 输出
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏与解释）：
{
  "volumes": [
    {
      "volume_no": 1,
      "title": "string（8 字以内，有画面感，不要写「第一卷」）",
      "arena": "string（这一阶在哪打、主要对手是谁；换地图就换这一项）",
      "goal": "string（这一阶要把故事推到哪，战略层）",
      "central_conflict": "string（这一阶最主要的对抗张力）",
      "exit_criteria": ["string（状态级毕业条件，满足任意一条即可封卷）"],
      "exit_state": "string（封卷后世界/主角变成什么样，下一阶的起点）",
      "soft_chapter_budget": {"min_chapters": 20, "max_chapters": 60}
    }
  ],
  "notes": "string（可选，给作者的设计取舍说明）"
}"""


def _dump(value: Any) -> str:
    if hasattr(value, "model_dump"):
        return json.dumps(value.model_dump(mode="json"), ensure_ascii=False, indent=2)
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except Exception:  # noqa: BLE001
        return str(value)


def _arcs(architecture: Any) -> list[dict[str, Any]]:
    raw = architecture.get("story_arcs") if isinstance(architecture, dict) else getattr(
        architecture, "story_arcs", None
    )
    out: list[dict[str, Any]] = []
    for arc in raw or []:
        if isinstance(arc, dict):
            out.append(arc)
        elif hasattr(arc, "model_dump"):
            out.append(arc.model_dump(mode="json"))
    return out


def _budget_for(scale: str, est_chapters: int, tiers: int) -> VolumeBudget:
    """按体量给一个软预算：全书章数 / 阶数，再留 ±40% 的浮动。

    预算只是节奏提示（低于 min 补收束幕、到 75% 推总爆发），所以宁可宽一点：
    窄了会让每一阶都被迫提前收束，宽了什么都不发生。
    """
    if tiers <= 0:
        tiers = 1
    center = max(6, est_chapters // tiers)
    min_chapters = max(5, round(center * 0.6))
    max_chapters = max(min_chapters + 5, round(center * 1.4))
    return VolumeBudget(min_chapters=min_chapters, max_chapters=max_chapters)


def build_volume_plan_prompt(
    *,
    architecture: Any,
    story_scale: str = "long_50w_plus",
    word_count_target: int = 500000,
    chapter_word_target: int = 2800,
) -> tuple[str, str]:
    arcs = _arcs(architecture)

    spine: dict[str, Any] = {}
    clock: list[Any] = []
    ending: Any = {}
    if isinstance(architecture, dict):
        spine = architecture.get("story_spine") or {}
        clock = architecture.get("world_escalation_clock") or []
        ending = architecture.get("ending_requirements") or {}

    arc_lines = []
    for arc in arcs:
        current_tag = "（当前幕）" if arc.get("current") else ""
        arc_lines.append(
            "- {aid}{current_tag}｜{name}｜顺序 {order}\n"
            "    目标：{goal}\n    张力：{tension}\n    退出条件：{exit}".format(
                aid=arc.get("arc_id", "?"),
                current_tag=current_tag,
                name=arc.get("arc_name", ""),
                order=arc.get("order_hint", "?"),
                goal=arc.get("arc_goal", ""),
                tension=arc.get("central_tension", ""),
                exit="；".join(arc.get("exit_conditions") or []),
            )
        )

    est_chapters = max(1, round(word_count_target / max(1, chapter_word_target)))
    scale_hint = {
        "short_1_5w": "短篇：1 阶",
        "novella_5_15w": "中短篇：1~2 阶",
        "medium_15_50w": "中长篇：2~4 阶",
        "long_50w_plus": "长篇连载：4~6 阶",
    }.get(story_scale, "长篇连载：4~6 阶")

    user_prompt = f"""## 全书体量
- 档位：{story_scale}（建议 {scale_hint}）
- 目标总字数约 {word_count_target} 字，单章约 {chapter_word_target} 字，合计约 {est_chapters} 章
- 每一阶的 `soft_chapter_budget` 按「全书章数 ÷ 阶数」上下浮动 40% 给，只作节奏提示

## 全书战略（已确认，不可改）
- 核心戏剧问题：{(spine or {}).get("central_dramatic_question", {}).get("content") if isinstance((spine or {}).get("central_dramatic_question"), dict) else (spine or {}).get("central_dramatic_question") or "（未定）"}
- 类型杠杆（每一环是「规则 → 另一种读法 → 可达反制层级」）：{_dump((spine or {}).get("core_causal_chain") or [])}

## 幕与升级层级（这些是「幕」，不是「卷」）
- 标注「当前幕」的是眼下正在演的那一幕，其余是升级层级：只给压力方向，
  一个层级可以覆盖一阶甚至多阶，**不要把它们一一对应成卷**。
- 你要做的是在这些层级之上，划出「换舞台 / 换对手 / 换代价」的台阶。
{chr(10).join(arc_lines) if arc_lines else "（架构里还没有 story_arcs，请按因果链自行划分 2~4 个台阶）"}

## 外部压力升级时钟
{_dump(clock)}

## 结局要求（不可提前兑现）
{_dump(ending)}

## 请输出
1. 全书分几阶：每阶的工作卷名 / 舞台与焦点 / 战略目标 / 核心冲突 / 收束状态；
2. 每阶 2~3 条**状态级**毕业条件，以及软章数预算；
3. 一句给作者的设计取舍说明。
"""
    return VOLUME_PLAN_SYSTEM_PROMPT, user_prompt


def validate_volume_plan(
    doc: VolumePlanDocument,
    *,
    architecture: Any,
    story_scale: str = "long_50w_plus",
) -> list[str]:
    """返回违规项（空列表表示通过）。这些错误会原样回灌给模型重试。"""
    errors: list[str] = []

    # 体量与阶数必须匹配。真实故障：50 万字长篇被规划成「1 卷 1-250 章」，
    # 卷目标直接写成全书结局——第一卷读完就没得写了。这不是措辞问题，
    # 是结构问题，所以放在闸门里而不是提示词里祈祷。
    min_volumes = {"medium_15_50w": 2, "long_50w_plus": 3}.get(story_scale, 1)
    if min_volumes > 1 and len(doc.volumes) < min_volumes:
        errors.append(
            f"{story_scale} 的书至少应分 {min_volumes} 阶，当前只有 {len(doc.volumes)} 阶。"
            "请按升级层级重新划分台阶，每阶的目标只覆盖本阶范围内的事。"
        )

    tiers = len(_arcs(architecture))
    if tiers and len(doc.volumes) > tiers + 2:
        # 一阶一个幕不是硬规则，但「阶数远多于幕数」通常说明在按章拆卷。
        errors.append(
            f"架构只给了 {tiers} 个升级层级，你划了 {len(doc.volumes)} 阶："
            "阶是按「换舞台 / 换对手」划的，不是按幕数或章数拆的。请合并重复的台阶。"
        )

    for vol in doc.volumes:
        if not vol.exit_criteria:
            errors.append(
                f"第 {vol.volume_no} 阶没有毕业条件：没有毕业条件就永远封不了卷。"
                "请写 2~3 条状态级条件（什么状态算走完这一阶）。"
            )
        elif len(vol.exit_criteria) > 4:
            errors.append(
                f"第 {vol.volume_no} 阶有 {len(vol.exit_criteria)} 条毕业条件："
                "超过 4 条通常说明在写情节清单，请收敛到 2~3 条状态。"
            )
    return errors


def _fallback_volume_plan(
    architecture: Any,
    *,
    story_scale: str = "long_50w_plus",
    word_count_target: int = 500000,
    chapter_word_target: int = 2800,
) -> VolumePlanDocument:
    """确定性兜底：把架构里的升级层级一档一阶地抬成台阶。

    模型不可用时宁可交出一份「明显很粗但没错」的阶梯，也不要抛 500：作者至少
    能看到全书大致几个阶段，再决定要不要重试。兜底**不编造情节**——舞台留空，
    目标与毕业条件直接取幕的目标与退出条件。
    """
    arcs = sorted(
        _arcs(architecture),
        key=lambda arc: (int(arc.get("order_hint") or 0), str(arc.get("arc_id") or "")),
    )
    est_chapters = max(1, round(word_count_target / max(1, chapter_word_target)))
    tiers = max(1, len(arcs))
    budget = _budget_for(story_scale, est_chapters, tiers)

    volumes: list[VolumePlanItem] = []
    for index, arc in enumerate(arcs, start=1):
        volumes.append(
            VolumePlanItem(
                volume_no=index,
                title=(str(arc.get("arc_name") or "").strip() or f"第 {index} 阶")[:60],
                arena="",
                goal=(str(arc.get("arc_goal") or "").strip() or "推进主线，完成本阶目标")[:300],
                central_conflict=(
                    str(arc.get("central_tension") or "").strip()
                    or "外部压力与内部代价的拉扯"
                )[:300],
                exit_criteria=[
                    str(item) for item in (arc.get("exit_conditions") or []) if str(item).strip()
                ][:3]
                or ["本阶的核心对抗出现不可逆的结果"],
                exit_state=(str(arc.get("exit_state_shift") or "").strip())[:300],
                soft_chapter_budget=budget,
            )
        )
    if not volumes:
        volumes = [
            VolumePlanItem(
                volume_no=1,
                title="第 1 阶",
                goal="推进主线，完成本阶目标",
                central_conflict="外部压力与内部代价的拉扯",
                exit_criteria=["本阶的核心对抗出现不可逆的结果"],
                soft_chapter_budget=_budget_for(story_scale, est_chapters, 1),
            )
        ]
    return VolumePlanDocument(
        volumes=volumes,
        notes="模型未返回可用的阶梯，已按架构的升级层级兜底；可点击重新规划。",
    )


async def generate_volume_plan(
    session: AsyncSession,
    *,
    architecture: Any,
    story_scale: str = "long_50w_plus",
    word_count_target: int = 500000,
    chapter_word_target: int = 2800,
    user_id: str | None = None,
) -> VolumePlanDocument:
    """生成卷级升级阶梯。失败两次后回退到「按升级层级抬台阶」。"""
    if not _arcs(architecture):
        # 没有幕就没有升级方向，阶梯只能是空壳——不如直接说清楚。
        raise HardValidationFailed(
            "卷级阶梯需要已确认的叙事架构（至少要有当前幕与升级层级），请先完成架构设计。"
        )

    system_prompt, user_prompt = build_volume_plan_prompt(
        architecture=architecture,
        story_scale=story_scale,
        word_count_target=word_count_target,
        chapter_word_target=chapter_word_target,
    )

    extra = ""
    last_errors: list[str] = []
    for attempt in range(2):
        try:
            response = await model_gateway.chat_completion(
                node="onboarding",
                task_name="规划卷级升级阶梯 (Volume Ladder v2)",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt + extra},
                ],
                session=session,
                user_id=user_id,
                prompt_template="volume_plan_v2",
                prompt_version="v2.0",
                temperature=0.5,
                # 不再排章节骨架，输出比 v1 小得多；8k 足够 6 阶 + 思考。
                max_tokens=8192,
                response_format={"type": "json_object"},
                schema_validator=VolumePlanDocument,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("volume_plan: 模型调用失败：%s", exc)
            response = None

        parsed = getattr(response, "parsed_json", None) if response else None
        doc: VolumePlanDocument | None = None
        if isinstance(parsed, VolumePlanDocument):
            doc = parsed
        elif isinstance(parsed, dict):
            try:
                doc = VolumePlanDocument.model_validate(parsed)
            except Exception as exc:  # noqa: BLE001
                last_errors = [f"结构不合法：{exc}"]
                logger.info("volume_plan: 输出结构不合法，重试：%s", exc)

        if doc is None:
            if response is not None and getattr(response, "provider", "") == "fake":
                return _fallback_volume_plan(
                    architecture,
                    story_scale=story_scale,
                    word_count_target=word_count_target,
                    chapter_word_target=chapter_word_target,
                )
            extra = (
                "\n\n【重试】上一次输出不是合法的阶梯 JSON，请严格按 Schema 重新输出完整 JSON。"
            )
            continue

        errors = validate_volume_plan(
            doc, architecture=architecture, story_scale=story_scale
        )
        if errors:
            last_errors = errors
            if attempt == 0:
                logger.info("volume_plan: 有 %s 处违规，定向重试", len(errors))
                extra = (
                    "\n\n【重试】上一次输出的阶梯有以下问题，请逐条修正后重新输出**完整** JSON：\n- "
                    + "\n- ".join(errors)
                )
                continue
            logger.warning("volume_plan: 两次都有违规，不再静默降级：%s", errors[:3])
            raise HardValidationFailed(
                "卷级阶梯两次都未通过校验：" + "；".join(errors[:4])
            )

        return doc

    # 两次都没给出合法 JSON：真实模型报错让作者重试，不拿确定性阶梯冒充成功。
    if response is not None and getattr(response, "provider", "") == "fake":
        return _fallback_volume_plan(
            architecture,
            story_scale=story_scale,
            word_count_target=word_count_target,
            chapter_word_target=chapter_word_target,
        )
    detail = "；".join(last_errors[:3]) if last_errors else "模型未返回合法 JSON"
    raise HardValidationFailed(f"卷级阶梯生成失败：{detail}，请重试")
