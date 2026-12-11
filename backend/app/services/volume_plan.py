"""卷结构与第一卷章节骨架的生成（Volume Plan v1）。

定位：架构（全书 + 单元弧）与蓝图（前 3 章细纲）之间的那一层。
它只回答三个问题：
1. 全书分几卷，每卷的目标 / 核心冲突 / 收束状态是什么；
2. 架构里的每个弧分别落在哪一卷；
3. 第一卷还没细纲的那些章，每章一句话要干什么、被什么挡住。

**刻意不做的事**：不写场景、不写 beat、不写台词、不定结局细节。
那些是导演台与 Narrator 的活。这一层一旦开始写情节，导演台就退化成抄写员，
作者也就失去了每一回合的真正选择权。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.schemas.volume_plan import (
    VolumePlanDocument,
    VolumePlanItem,
    arc_ids_of,
)
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.volume_plan")


VOLUME_PLAN_SYSTEM_PROMPT = """你是商业网文的结构规划师。你的任务不是写故事，而是**给故事搭骨架**。

## 你只输出四样东西
1. 全书分几卷，每卷的：标题 / 战略目标 / 核心冲突 / 收束时的世界状态；
2. 每个「单元剧情弧」归属哪一卷（必须全部有归属，不能漏、不能重复）；
3. 第一卷里尚未细纲的章节，每章一句话：这章要推进什么、被什么挡住；
4. 必要时给作者一句设计取舍说明。

## 硬约束
- **禁止写具体情节**：不写场景、不写对话、不写 beat、不写"第 X 章主角在 A 地点遇到 B"。
  只允许写「目标」与「阻力」这种策略层描述。写了具体情节就是越界。
- 不得与已确认的架构矛盾：弧的目标、章节区间、收束状态都必须以架构为准，
  你只是在弧之上加一层「卷」的组织方式。
- 弧的顺序不能乱：后一卷的弧不得包含前一卷弧的收束结果。
- 卷数要和体量匹配：短篇 1 卷，中短篇 1~2 卷，中长篇 2~4 卷，长篇 4~8 卷。
  宁可少分，不要为了凑数把一卷拆成两卷。
- **每卷的 goal 只覆盖本卷章节区间内的事**。全书结局、终极真相不得写进第一卷目标——
  那会让第一卷读完就没得写了。
- 章节骨架必须从「第一个还没有细纲的章」开始，且章号严格递增。
- 章节骨架**只排接下来的 6~12 章**，不必排满整卷；排得越远越容易变成瞎猜。
- 骨架里**不得揭示谜底、不得写「某人首次出现」「发现某人的真实身份」这类情节事件**。
  只写「这一章要推进什么」与「被什么挡住」。谜底何时揭是架构的伏笔窗口说了算。
  反例（不要这样写）：`林澈通过苏晚的线索，初步了解锚点者的存在与静默的真相`。
  正例（这样写）：`林澈顺着一条不可靠的线索追查，却被对方的谨慎挡在门外`。

## 输出
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏与解释）：
{
  "volumes": [
    {
      "volume_no": 1,
      "title": "string（8 字以内，有画面感，不要写「第一卷」）",
      "goal": "string（这一卷要把故事推到哪，战略层）",
      "central_conflict": "string（这一卷最主要的对抗张力）",
      "arc_ids": ["arc_01", "arc_02"],
      "chapter_range": "1-30",
      "exit_state": "string（本卷结束时世界/主角必须变成什么样）"
    }
  ],
  "volume_one_chapters": [
    {
      "chapter_no": 4,
      "title": "string（8 字以内）",
      "goal": "string（这章要推进什么，一句话）",
      "conflict": "string（这章的主要阻力，一句话）",
      "arc_id": "arc_01"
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


def _planned(planned_chapters: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [c for c in (planned_chapters or []) if isinstance(c, dict)]


def first_new_chapter(planned_chapters: list[dict[str, Any]] | None) -> int:
    """第一个还没有细纲的章号。骨架必须从这里开始。"""
    numbers = [int(c.get("chapter_no") or 0) for c in _planned(planned_chapters)]
    numbers = [n for n in numbers if n > 0]
    return (max(numbers) + 1) if numbers else 1


def build_volume_plan_prompt(
    *,
    architecture: Any,
    planned_chapters: list[dict[str, Any]] | None = None,
    story_scale: str = "long_50w_plus",
    word_count_target: int = 500000,
    chapter_word_target: int = 2800,
) -> tuple[str, str]:
    arcs = _arcs(architecture)
    planned = _planned(planned_chapters)
    start_no = first_new_chapter(planned)

    spine = {}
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
            "    目标：{goal}\n    张力：{tension}\n    可用条件：{leverage}\n"
            "    退出条件：{exit}\n    收束：{shift}".format(
                aid=arc.get("arc_id", "?"),
                current_tag=current_tag,
                name=arc.get("arc_name", ""),
                order=arc.get("order_hint", "?"),
                goal=arc.get("arc_goal", ""),
                tension=arc.get("central_tension", ""),
                leverage="；".join(arc.get("entry_leverage") or []),
                exit="；".join(arc.get("exit_conditions") or []),
                shift=arc.get("exit_state_shift", ""),
            )
        )

    planned_lines = [
        f"- 第 {c.get('chapter_no')} 章《{c.get('title') or c.get('working_title') or ''}》："
        f"{c.get('goal') or c.get('chapter_goal') or ''}"
        for c in planned
    ]

    est_chapters = max(1, round(word_count_target / max(1, chapter_word_target)))
    scale_hint = {
        "short_1_5w": "短篇：1 卷",
        "novella_5_15w": "中短篇：1~2 卷",
        "medium_15_50w": "中长篇：2~4 卷",
        "long_50w_plus": "长篇连载：4~8 卷",
    }.get(story_scale, "长篇连载：4~8 卷")

    # 架构现在只给幕的先后（order_hint），不再给卷号；卷的划分完全由这里决定。
    # 必须点破，否则卷规划会照抄「全书一卷」——实测过一次：50 万字被规划成
    # 1 卷 1-250 章，卷目标直接写成了全书结局。
    placeholder_note = (
        "\n## ⚠ 关于分卷\n"
        "架构只给幕的先后顺序（没有卷号）。请按上面的体量档位与幕的规模**自行划分卷**，"
        "把幕按顺序分配到各卷；不要输出 1 卷装下全书。\n"
    )

    user_prompt = f"""## 全书体量
- 档位：{story_scale}（建议 {scale_hint}）
- 目标总字数约 {word_count_target} 字，单章约 {chapter_word_target} 字，合计约 {est_chapters} 章
{placeholder_note}

## 全书战略（已确认，不可改）
- 核心戏剧问题：{(spine or {}).get("central_dramatic_question", {}).get("content") if isinstance((spine or {}).get("central_dramatic_question"), dict) else (spine or {}).get("central_dramatic_question") or "（未定）"}
- 类型杠杆（每一环是「规则 → 另一种读法 → 可达反制层级」）：{_dump((spine or {}).get("core_causal_chain") or [])}

## 幕与升级层级（按顺序分配到卷；标注了「当前幕」的是眼下正在演的那一幕）
- 「当前幕」写细，按 `soft_span` 约束近端章数；其余是升级层级：只给压力方向，
  一个层级可以覆盖多卷，不要把它当成一章一幕。
{chr(10).join(arc_lines) if arc_lines else "（架构里还没有 story_arcs，请按因果链自行划分 2~4 个阶段作为弧的替身）"}

## 外部压力升级时钟
{_dump(clock)}

## 结局要求（不可提前兑现）
{_dump(ending)}

## 已有细纲的章节（不要重复规划，骨架从第 {start_no} 章开始）
{chr(10).join(planned_lines) if planned_lines else "（暂无）"}

## 请输出
1. 卷划分：每卷的标题 / 目标 / 核心冲突 / 包含哪些弧 / 章节区间 / 收束状态；
2. 第 {start_no} 章起、第一卷内的章节骨架（只给目标与阻力，不写场景）；
3. 一句给作者的设计取舍说明。
"""
    return VOLUME_PLAN_SYSTEM_PROMPT, user_prompt


def validate_volume_plan(
    doc: VolumePlanDocument,
    *,
    architecture: Any,
    first_chapter: int,
    story_scale: str = "long_50w_plus",
) -> list[str]:
    """返回违规项（空列表表示通过）。这些错误会原样回灌给模型重试。"""
    errors: list[str] = []
    valid_ids = arc_ids_of(architecture)

    # 体量与卷数必须匹配。真实故障：50 万字长篇被规划成「1 卷 1-250 章」，
    # 卷目标直接写成全书结局——第一卷读完就没得写了。这不是措辞问题，
    # 是结构问题，所以放在闸门里而不是提示词里祈祷。
    min_volumes = {"medium_15_50w": 2, "long_50w_plus": 3}.get(story_scale, 1)
    if min_volumes > 1 and len(doc.volumes) < min_volumes:
        errors.append(
            f"{story_scale} 的书至少应分 {min_volumes} 卷，当前只有 {len(doc.volumes)} 卷。"
            "请按单元弧的规模重新划分卷，每卷的目标只覆盖本卷章节区间内的事。"
        )

    if valid_ids:
        used: set[str] = set()
        for vol in doc.volumes:
            for arc_id in vol.arc_ids:
                if arc_id not in valid_ids:
                    errors.append(
                        f"第 {vol.volume_no} 卷引用了不存在的弧 `{arc_id}`"
                        f"（合法值：{', '.join(sorted(valid_ids))}）"
                    )
                used.add(arc_id)
        missing = valid_ids - used
        if missing:
            errors.append(
                f"以下弧没有分配到任何卷：{', '.join(sorted(missing))}。"
                "每个弧都必须归属且只归属一卷。"
            )

    if doc.volume_one_chapters:
        first = doc.volume_one_chapters[0].chapter_no
        if first != first_chapter:
            errors.append(
                f"第一卷章节骨架必须从第 {first_chapter} 章开始"
                f"（前 {first_chapter - 1} 章已有细纲），当前从第 {first} 章开始"
            )
        for stub in doc.volume_one_chapters:
            if stub.arc_id and valid_ids and stub.arc_id not in valid_ids:
                errors.append(
                    f"第 {stub.chapter_no} 章的 arc_id `{stub.arc_id}` 不存在"
                )

    vol1 = doc.volumes[0] if doc.volumes else None
    if vol1 and doc.volume_one_chapters:
        last = doc.volume_one_chapters[-1].chapter_no
        nums = [int(n) for n in _numbers(vol1.chapter_range)]
        if len(nums) >= 2 and nums[-1] < last:
            errors.append(
                f"第一卷 chapter_range 是 {vol1.chapter_range}，但章节骨架排到了第 {last} 章"
            )
    return errors


def _numbers(text: str) -> list[str]:
    import re

    return re.findall(r"\d+", text or "")


def _backfill_stub_arcs(doc: VolumePlanDocument, architecture: Any) -> VolumePlanDocument:
    """给没分到幕的骨架补一个最可能的归属。

    幕已不再携带章节区间，「按章号反查」不再可行。改按**卷内顺序**推：每一卷
    的骨架依次归属该卷登记的幕，同一幕至少吸收 `soft_span.min_chapters`
    章（没有 soft_span 时按 3 章），骨架多于幕时多出来的归最后一幕。
    只在模型没写 `arc_id` 时补，不覆盖模型给出的判断。
    """
    arcs = _arcs(architecture)
    if not arcs:
        return doc
    by_id = {str(arc.get("arc_id")): arc for arc in arcs if arc.get("arc_id")}
    # 只看第一卷：`volume_one_chapters` 里只有第一卷的骨架，拿第二卷的弧去补
    # 会补出「第 4 章写着 arc_03」这种错位。
    target_volumes = [doc.volumes[0]] if doc.volumes else []
    for vol in target_volumes:
        vol_arcs = [by_id[aid] for aid in vol.arc_ids if aid in by_id]
        stubs = [s for s in doc.volume_one_chapters if not s.arc_id]
        if not vol_arcs or not stubs:
            continue
        cursor = 0
        for stub in stubs:
            arc = vol_arcs[min(cursor, len(vol_arcs) - 1)]
            stub.arc_id = str(arc.get("arc_id") or "")
            span = arc.get("soft_span") or {}
            min_chapters = 0
            if isinstance(span, dict):
                try:
                    min_chapters = max(1, int(span.get("min_chapters") or 0))
                except (TypeError, ValueError):
                    min_chapters = 0
            min_chapters = min_chapters or 3
            taken = sum(1 for s in stubs if s.arc_id == arc.get("arc_id"))
            if taken >= min_chapters:
                cursor = min(cursor + 1, len(vol_arcs) - 1)
            if stub.arc_id:
                logger.info(
                    "volume_plan: 第 %s 章的 arc_id 由空补为 %s（按卷内顺序）",
                    stub.chapter_no,
                    stub.arc_id,
                )
    return doc


def _fallback_volume_plan(
    architecture: Any,
    *,
    planned_chapters: list[dict[str, Any]] | None = None,
) -> VolumePlanDocument:
    """确定性兜底：把架构里已有的 `volume_no` 分组，一卷不编造情节。

    模型不可用时宁可交出一份「明显很粗但没错」的卷结构，也不要抛 500：
    作者至少能看到弧是怎么分组的，再决定要不要重试。
    """
    arcs = _arcs(architecture)
    # 幕已不带卷号：兜底只分一卷，把所有幕按顺序放进去，由作者再决定拆不拆。
    grouped: dict[int, list[dict[str, Any]]] = {1: list(arcs)}

    volumes: list[VolumePlanItem] = []
    for idx, vol_no in enumerate(sorted(grouped), start=1):
        items = grouped[vol_no]
        goal = "；".join(a.get("arc_goal", "") for a in items if a.get("arc_goal"))
        tension = "；".join(
            a.get("central_tension", "") for a in items if a.get("central_tension")
        )
        exit_state = "；".join(
            a.get("exit_state_shift", "") for a in items if a.get("exit_state_shift")
        )
        volumes.append(
            VolumePlanItem(
                volume_no=idx,
                title=f"第 {idx} 阶段",
                goal=(goal or "推进主线，完成本阶段目标")[:300],
                central_conflict=(tension or "外部压力与内部代价的拉扯")[:300],
                arc_ids=[str(a.get("arc_id")) for a in items if a.get("arc_id")],
                chapter_range="",
                exit_state=(exit_state or "")[:300],
            )
        )

    return VolumePlanDocument(
        volumes=volumes,
        volume_one_chapters=[],
        notes="模型未返回可用的卷结构，已按架构里的单元弧分组兜底；可点击重新生成。",
    )


async def generate_volume_plan(
    session: AsyncSession,
    *,
    architecture: Any,
    planned_chapters: list[dict[str, Any]] | None = None,
    story_scale: str = "long_50w_plus",
    word_count_target: int = 500000,
    chapter_word_target: int = 2800,
    user_id: str | None = None,
) -> VolumePlanDocument:
    """生成卷结构与第一卷章节骨架。失败两次后回退到确定性分组。"""
    if not _arcs(architecture):
        # 没有弧就没有可分配的单元，卷结构只能是空壳——不如直接说清楚。
        raise HardValidationFailed(
            "卷结构规划需要已确认的叙事架构（至少要有单元剧情弧），请先完成架构设计。"
        )

    system_prompt, user_prompt = build_volume_plan_prompt(
        architecture=architecture,
        planned_chapters=planned_chapters,
        story_scale=story_scale,
        word_count_target=word_count_target,
        chapter_word_target=chapter_word_target,
    )
    start_no = first_new_chapter(planned_chapters)

    extra = ""
    last_errors: list[str] = []
    for attempt in range(2):
        try:
            response = await model_gateway.chat_completion(
                node="onboarding",
                task_name="规划卷结构与第一卷章节骨架 (Volume Plan v1)",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt + extra},
                ],
                session=session,
                user_id=user_id,
                prompt_template="volume_plan_v1",
                prompt_version="v1.0",
                temperature=0.5,
                # 12k 而不是 8k：思考模型在结构化节点上也会真思考（实测同一台服务上
                # 去掉 response_format 后 reasoning 从 0 涨到 1800+），思考与正文共用
                # 这一个窗口。8k 时正文只剩 4~6k，够写 3 卷但不够写 5 卷 + 12 章骨架，
                # 一旦撞上 length 就要整轮重发（30 秒起步）。这里留出余量。
                max_tokens=12288,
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
                return _fallback_volume_plan(architecture, planned_chapters=planned_chapters)
            extra = (
                "\n\n【重试】上一次输出不是合法的卷结构 JSON，请严格按 Schema 重新输出完整 JSON。"
            )
            continue

        # 先按章节区间校正 arc_id，再校验：模型经常把 arc_id 写成 null，
        # 那不是「它选错了弧」，只是懒得复述。校正完再校验，才不会为这种
        # 可自动修复的问题白白重跑一次 15 分钟的调用。
        doc = _backfill_stub_arcs(doc, architecture)

        errors = validate_volume_plan(
            doc,
            architecture=architecture,
            first_chapter=start_no,
            story_scale=story_scale,
        )
        if errors:
            last_errors = errors
            if attempt == 0:
                logger.info("volume_plan: 有 %s 处违规，定向重试", len(errors))
                extra = (
                    "\n\n【重试】上一次输出的卷结构有以下问题，请逐条修正后重新输出**完整** JSON：\n- "
                    + "\n- ".join(errors)
                )
                continue
            logger.warning("volume_plan: 两次都有违规，降级兜底：%s", errors[:3])
            return _fallback_volume_plan(architecture, planned_chapters=planned_chapters)

        return doc

    if last_errors:
        logger.warning("volume_plan: 最终失败，降级兜底：%s", last_errors[:3])
    return _fallback_volume_plan(architecture, planned_chapters=planned_chapters)
