"""卷与幕的运行时指针：换幕、封卷、抬下一阶。

## 这个模块解决什么

设计文档把「卷」写成目标树上的 `goals(level='volume')`，把「幕」写成
`projects.narrative_architecture.story_arcs`。但在此之前**没有任何代码移动这两个
指针**：

- `current` 幕在架构确认时被派生一次，之后再没人改过——写 200 章仍在演第一幕；
- 新章一律挂 `ref_no` 最小的那一卷——第二卷以后的目标行永远是 0 章；
- 建书时把 4 个卷壳全插进去，`plan_next_volume` 取最后一卷判「上一卷没写完」，
  于是永远 409。

后果不是「卷规划错了」，而是**卷与幕根本不发生位移**：全书其实是「一个无限长的
第一卷 + 一个永不结束的第一幕」。

## 三条规则

1. **卷是容器，幕是容器里的珍珠。** 卷不预分配幕；幕走完了才抬下一颗。
2. **章号范围是事后事实。** 封卷那一刻才写 `end_chapter`，开卷那一刻写
   `start_chapter`；任何时候都不预写「第 1-30 章」。
3. **指针只前进，不改历史。** 已封的卷不重开；已解决的幕保留
   `resolved_at_chapter`，重算时也不会再被抬上来。

## 判定谁来做

「这一幕的退出条件满足了吗」「这一卷毕业了吗」都是语义判断，本模块不做模型调用：
判定结果由**终稿对账**（`ChapterStateCommitter`，它已经在读整章正文）顺手给出，
本模块只负责按判定结果移动指针。这样每章不增加一次调用，也不会出现两个模型
对同一件事各说一套。

确定性兜底：幕长超过 `soft_span.max_chapters` 仍未判定达成，按「这一幕写大了」
处理——强制收束，交给下一幕。没有这个出口，条件写得不可达时全书会卡死在一幕里。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.core.model_config import model_config_manager
from app.db.session import fetch_all, fetch_one
from app.services.common import ambient_transaction, json_dumps, transaction

logger = logging.getLogger("noveldirector.volume_state")

#: `goals.status` 的三种卷语义。复用既有枚举，不新增取值：
#: planned = 还没抬上来 / active = 正在写 / closed = 已封卷。
VOLUME_PLANNED = "pending"
VOLUME_ACTIVE = "active"
VOLUME_CLOSED = "achieved"

#: 没有 `soft_span` 的幕，兜底认为写到这么多章就该收束。
_DEFAULT_ARC_MAX_CHAPTERS = 12


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


async def load_ladder(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """全书阶梯（设计）。建书时写进 `projects.volume_ladder`，封一卷抬一阶。"""
    row = await fetch_one(
        session, "SELECT volume_ladder FROM projects WHERE id = :pid", pid=project_id
    )
    raw = (row or {}).get("volume_ladder") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


async def list_volumes(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """已物化的卷（运行时事实），按阶号升序。"""
    return await fetch_all(
        session,
        """
        SELECT g.id, g.ref_no, g.title, g.description, g.status,
               g.start_chapter, g.end_chapter, g.completion_detail,
               g.promised_payoff,
               count(c.id) AS chapters,
               count(c.id) FILTER (WHERE c.status IN ('finalized', 'published')) AS finalized
          FROM goals g
          LEFT JOIN goals cg ON cg.parent_id = g.id AND cg.level = 'chapter'
          LEFT JOIN chapters c ON c.goal_id = cg.id
         WHERE g.project_id = :pid AND g.level = 'volume'
         GROUP BY g.id
         ORDER BY g.ref_no
        """,
        pid=project_id,
    )


async def active_volume(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    """当前正在写的那一卷。没有就是「该抬下一阶了」。"""
    for volume in await list_volumes(session, project_id):
        if volume.get("status") == VOLUME_ACTIVE:
            return volume
    return None


def _budget(volume: dict[str, Any] | None) -> dict[str, int]:
    detail = (volume or {}).get("completion_detail") or {}
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except json.JSONDecodeError:
            detail = {}
    budget = (detail or {}).get("soft_chapter_budget") or {}
    try:
        low = int(budget.get("min_chapters") or 0)
    except (TypeError, ValueError):
        low = 0
    try:
        high = int(budget.get("max_chapters") or 0)
    except (TypeError, ValueError):
        high = 0
    return {"min_chapters": low, "max_chapters": high}


def chapters_in_volume(volume: dict[str, Any] | None, chapter_no: int) -> int:
    """这一卷已经写到第几章（含本章）。`start_chapter` 是开卷时记下的事实。"""
    if not volume:
        return 0
    start = _as_int(volume.get("start_chapter")) or 1
    return max(1, chapter_no - start + 1)


def needs_climax(volume: dict[str, Any] | None, chapter_no: int) -> bool:
    """章数逼近预算上限（75%）还没毕业 → 下一幕必须是卷末总爆发。"""
    budget = _budget(volume)
    high = budget.get("max_chapters") or 0
    if high <= 0:
        return False
    threshold = max(budget.get("min_chapters") or 0, round(high * 0.75))
    return chapters_in_volume(volume, chapter_no) >= threshold


# ---------------------------------------------------------------------------
# 写：物化卷
# ---------------------------------------------------------------------------
async def _book_goal_id(session: AsyncSession, project_id: str) -> str | None:
    row = await fetch_one(
        session,
        "SELECT id FROM goals WHERE project_id = :pid AND level = 'book' "
        "ORDER BY ref_no LIMIT 1",
        pid=project_id,
    )
    return str(row["id"]) if row else None


async def _insert_volume(
    session: AsyncSession,
    project_id: str,
    *,
    ref_no: int,
    title: str,
    goal: str,
    exit_state: str,
    detail: dict[str, Any],
    start_chapter: int,
) -> dict[str, Any] | None:
    parent = await _book_goal_id(session, project_id)
    plan = await fetch_one(
        session, "SELECT current_plan_version_id FROM projects WHERE id = :pid", pid=project_id
    )
    return await fetch_one(
        session,
        """
        INSERT INTO goals
            (project_id, parent_id, level, ref_no, title, description,
             status, progress, structural_completion, promised_payoff,
             hook_type, plan_version_id, start_chapter, completion_detail)
        VALUES
            (:pid, :parent, 'volume', :ref, :title, :description,
             'active', 0.05, 0.05, :payoff,
             'milestone', :plan, :start, CAST(:detail AS JSONB))
        RETURNING id, ref_no, title, status, start_chapter
        """,
        pid=project_id,
        parent=parent,
        ref=ref_no,
        title=title,
        description=goal,
        payoff=exit_state or goal,
        plan=(plan or {}).get("current_plan_version_id"),
        start=start_chapter,
        detail=json_dumps(detail),
    )


async def ensure_active_volume(
    session: AsyncSession, project_id: str, *, chapter_no: int = 1
) -> dict[str, Any] | None:
    """保证有一卷处于 active；没有就从阶梯里抬下一阶。

    建书只物化第一阶，所以这里既是「建书后第一次」也是「每封一卷之后」的入口。
    阶梯走完了还有新章要写：按全书目标补一个兜底卷——宁可给一个粗卷名，也不要
    让章节挂空父级（`plan_next_volume` 的「上一卷没写完」死锁就是这么来的）。
    """
    current = await active_volume(session, project_id)
    if current:
        return current

    volumes = await list_volumes(session, project_id)
    next_no = max([int(v.get("ref_no") or 0) for v in volumes] or [0]) + 1
    ladder = {int(item.get("volume_no") or 0): item for item in await load_ladder(session, project_id)}
    tier = ladder.get(next_no)

    if tier:
        detail = {
            "arena": tier.get("arena") or "",
            "central_conflict": tier.get("central_conflict") or "",
            "exit_criteria": list(tier.get("exit_criteria") or []),
            "soft_chapter_budget": tier.get("soft_chapter_budget") or {},
            "source": "ladder",
        }
        inserted = await _insert_volume(
            session,
            project_id,
            ref_no=next_no,
            title=str(tier.get("title") or f"第 {next_no} 阶")[:60],
            goal=str(tier.get("goal") or "")[:300],
            exit_state=str(tier.get("exit_state") or "")[:300],
            detail=detail,
            start_chapter=chapter_no,
        )
        logger.info("volume_state: 抬上第 %s 阶《%s》", next_no, tier.get("title"))
        return inserted

    book = await fetch_one(
        session,
        "SELECT title, description FROM goals WHERE project_id = :pid AND level = 'book' "
        "ORDER BY ref_no LIMIT 1",
        pid=project_id,
    )
    inserted = await _insert_volume(
        session,
        project_id,
        ref_no=next_no,
        title=f"第 {next_no} 卷",
        goal=str((book or {}).get("description") or "推进全书目标")[:300],
        exit_state="",
        detail={"source": "book_goal", "exit_criteria": [], "soft_chapter_budget": {}},
        start_chapter=chapter_no,
    )
    logger.info("volume_state: 阶梯已走完，按全书目标补第 %s 卷", next_no)
    return inserted


async def close_volume(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    summary: str = "",
    evidence: str = "",
    next_chapter_no: int | None = None,
) -> dict[str, Any]:
    """封卷：章号范围在这一刻成为事实，然后抬下一阶。

    卷名保持工作卷名——「按真实剧情改正式卷名」需要一次模型调用，而这一步在
    定稿链路里，失败会拖垮定稿。作者可以在书架改标题，这里不阻塞。
    """
    current = await active_volume(session, project_id)
    if not current:
        return {"closed": None, "next": None}

    detail = (current.get("completion_detail") or {})
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except json.JSONDecodeError:
            detail = {}
    detail = dict(detail or {})
    detail["closed_at_chapter"] = chapter_no
    detail["close_summary"] = summary[:500]
    detail["close_evidence"] = evidence[:300]

    async with transaction(session):
        await session.execute(
            text(
                """
                UPDATE goals
                   SET status = 'achieved', end_chapter = :end, progress = 100,
                       structural_completion = 1,
                       completion_detail = CAST(:detail AS JSONB),
                       updated_at = now()
                 WHERE project_id = :pid AND id = :gid
                """
            ),
            {
                "pid": project_id,
                "gid": current["id"],
                "end": chapter_no,
                "detail": json_dumps(detail),
            },
        )
    logger.info(
        "volume_state: 第 %s 卷封卷 CH%s（%s 章）",
        current.get("ref_no"),
        chapter_no,
        chapter_no - (_as_int(current.get("start_chapter")) or 1) + 1,
    )

    nxt = await ensure_active_volume(
        session, project_id, chapter_no=(next_chapter_no or chapter_no + 1)
    )
    return {"closed": current, "next": nxt}


async def reopen_volume(
    session: AsyncSession, project_id: str, *, chapter_no: int
) -> dict[str, Any] | None:
    """把当前卷退回 active（作者提前封卷后反悔，或封错了）。"""
    volumes = await list_volumes(session, project_id)
    target = None
    for volume in volumes:
        if volume.get("status") == VOLUME_CLOSED:
            end = _as_int(volume.get("end_chapter"))
            if end is not None and end >= chapter_no:
                target = volume
    if not target:
        return None
    async with transaction(session):
        await session.execute(
            text(
                "UPDATE goals SET status = 'active', end_chapter = NULL, "
                "progress = 50, structural_completion = 0.5, updated_at = now() "
                "WHERE project_id = :pid AND id = :gid"
            ),
            {"pid": project_id, "gid": target["id"]},
        )
    return await active_volume(session, project_id)


# ---------------------------------------------------------------------------
# 幕：抬下一颗珍珠
# ---------------------------------------------------------------------------
def current_arc(architecture: dict[str, Any] | None) -> dict[str, Any] | None:
    for arc in (architecture or {}).get("story_arcs") or []:
        if isinstance(arc, dict) and arc.get("current"):
            return arc
    return None


def _arc_started(arc: dict[str, Any] | None) -> int | None:
    return _as_int((arc or {}).get("started_at_chapter"))


def arc_chapters(arc: dict[str, Any] | None, chapter_no: int) -> int:
    """这一幕演到第几章（含本章）。

    `started_at_chapter` 缺失时按**全书第 1 章**算，不按「本章」算。原因：
    架构确认时派生出来的第一幕没有任何人写 `started_at_chapter`，如果按「本章
    是这一幕的第一章」兜底，`arc_is_overlong` 就永远返回 False——那条「条件写
    不可达时强制收束」的唯一出口等于不存在，老项目会一直卡在第一幕里。
    """
    start = _arc_started(arc) or 1
    return max(1, chapter_no - start + 1)


def arc_is_overlong(arc: dict[str, Any] | None, chapter_no: int) -> bool:
    """幕长超过 soft_span 上限仍未判定达成 → 这一幕写大了，强制收束。

    这是「毕业条件永远不满足」的唯一出口。没有它，退出条件写得不可达时
    全书会卡在同一幕里，卷也永远封不了。
    """
    if not arc:
        return False
    span = arc.get("soft_span") or {}
    try:
        limit = int((span or {}).get("max_chapters") or 0)
    except (TypeError, ValueError):
        limit = 0
    limit = limit or _DEFAULT_ARC_MAX_CHAPTERS
    return arc_chapters(arc, chapter_no) >= limit


async def _write_arcs(
    session: AsyncSession, project_id: str, arcs: list[dict[str, Any]]
) -> None:
    """只写 `story_arcs` 这一块。

    整份文档重写会经过 `validate_document` 的规范化，那里会把「作者确认过」
    的状态一并重算；指针推进只该动幕，不该顺手改动别的字段。
    """
    await session.execute(
        text(
            "UPDATE projects SET narrative_architecture = jsonb_set("
            "narrative_architecture, '{story_arcs}', CAST(:arcs AS JSONB), true), "
            "updated_at = now() WHERE id = :pid"
        ),
        {"pid": project_id, "arcs": json_dumps(arcs)},
    )


async def advance_arc(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    resolved_at_chapter: int | None = None,
    evidence: str = "",
    volume: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """把 `current` 交给下一幕：先抬架构里已写好的升级层级，抬完了才现场生成。

    架构给的是 3~4 档阶梯——它们就是「下一幕」的默认答案。只有在阶梯也走完、
    而这一卷还没封的时候，才需要一次模型调用长出新的一幕（`grow_arc`）。

    两个章号是两个事实，不能共用一个：
    * `chapter_no`：**下一幕从这一章开始**（`started_at_chapter`）；
    * `resolved_at_chapter`：**上一幕是被哪一章结束的**。缺省等于 `chapter_no`，
      只在「上一幕早就结束了、这里只是补抬指针」时才该省略。
    """
    row = await fetch_one(
        session,
        "SELECT narrative_architecture FROM projects WHERE id = :pid",
        pid=project_id,
    )
    architecture = (row or {}).get("narrative_architecture") or {}
    if isinstance(architecture, str):
        try:
            architecture = json.loads(architecture)
        except json.JSONDecodeError:
            architecture = {}
    arcs = [arc for arc in architecture.get("story_arcs") or [] if isinstance(arc, dict)]
    if not arcs:
        return None

    done = current_arc(architecture)
    if done is not None:
        done["current"] = False
        if _as_int(done.get("resolved_at_chapter")) is None:
            done["resolved_at_chapter"] = (
                resolved_at_chapter if resolved_at_chapter is not None else chapter_no
            )
            if evidence:
                done["exit_evidence"] = evidence[:300]

    upcoming = [
        arc
        for arc in arcs
        if not arc.get("current") and _as_int(arc.get("resolved_at_chapter")) is None
    ]
    upcoming.sort(key=lambda arc: (int(arc.get("order_hint") or 0), str(arc.get("arc_id") or "")))

    if upcoming:
        nxt = upcoming[0]
        nxt["current"] = True
        if _as_int(nxt.get("started_at_chapter")) is None:
            nxt["started_at_chapter"] = chapter_no
        await _write_arcs(session, project_id, arcs)
        logger.info("volume_state: 抬上第 %s 幕 %s", nxt.get("order_hint"), nxt.get("arc_id"))
        return nxt

    grown = await grow_arc(
        session, project_id, arcs=arcs, chapter_no=chapter_no, volume=volume
    )
    if grown is None:
        return None
    arcs.append(grown)
    await _write_arcs(session, project_id, arcs)
    logger.info("volume_state: 阶梯已走完，现场生成新幕 %s", grown.get("arc_id"))
    return grown


def _next_arc_id(arcs: list[dict[str, Any]], order: int) -> str:
    used = {str(arc.get("arc_id") or "") for arc in arcs}
    candidate = f"arc_{order:02d}"
    if candidate not in used:
        return candidate
    index = order
    while f"arc_{index:02d}" in used:
        index += 1
    return f"arc_{index:02d}"


def fallback_arc(
    arcs: list[dict[str, Any]], volume: dict[str, Any] | None
) -> dict[str, Any]:
    """没有模型也要有下一幕：把卷目标收成一条「过渡局面」。

    这是确定性兜底，不编造情节：目标取卷目标，退出条件写成「出现一个不可逆的
    结果」——它一定会在几章内达成，所以不会把书卡死。
    """
    order = max([int(arc.get("order_hint") or 0) for arc in arcs] or [0]) + 1
    goal = str((volume or {}).get("description") or "").strip() or "推进本卷目标"
    return {
        "local_key": _next_arc_id(arcs, order),
        "arc_id": _next_arc_id(arcs, order),
        "arc_name": "过渡局面",
        "order_hint": order,
        "current": True,
        "arc_goal": goal[:200],
        "central_tension": "旧局面已经结束，新压力还没成形",
        "entry_leverage": [],
        "exit_conditions": ["本幕的对抗出现一个不可逆的结果"],
        "target_threads": [],
        "target_character_arc_stages": [],
        "tone_and_relief_beat": "",
        "exit_state_shift": "",
        "soft_span": {"min_chapters": 3, "max_chapters": 8},
        "started_at_chapter": None,
        "resolved_at_chapter": None,
    }


ARC_GROW_SYSTEM_PROMPT = """你是长篇连载的幕间规划师。上一幕刚刚走完，下一幕还没写。

你的任务：给**下一幕**写一个局面（不是情节）。

## 只写这些
- `arc_name`：这一幕换到了什么处境（一句话，如「从被动承受者变成规则的使用者」）
- `arc_goal`：这一幕要打通的局部局面
- `central_tension`：这一幕的对抗张力
- `entry_leverage`：**此刻在场、可用**的客观条件（人、物、还没关上的规则缝隙）。
  写「有什么」，不要写「怎么用」——怎么用是读者的选择。
- `exit_conditions`：状态级的结束条件（满足任意一条即算走完），不写章号
- `exit_state_shift`：这一幕结束时不可逆的位移
- `soft_span`：{min_chapters, max_chapters}，这一幕的节奏上限

## 硬约束
- 不写场景、不写台词、不写「第 X 章谁做了什么」。
- 不提前兑现全书终局、终极真相或后续大高潮。
- 必须承接上一幕的真实结果：人还在哪、丢了什么、谁盯上了他。
- 必须服务当前卷的毕业条件，但**不要**直接把毕业条件抄成幕目标。
- 只输出一个 JSON 对象，不要数组、不要 Markdown。"""


async def _recent_canon(
    session: AsyncSession, project_id: str, limit: int = 3
) -> list[str]:
    rows = await fetch_all(
        session,
        """
        SELECT chapter_no, description
          FROM canon_events
         WHERE project_id = :pid AND event_type = 'chapter_finalize'
         ORDER BY chapter_no DESC
         LIMIT :limit
        """,
        pid=project_id,
        limit=limit,
    )
    return [f"第 {row['chapter_no']} 章：{row['description']}" for row in reversed(rows)]


async def grow_arc(
    session: AsyncSession,
    project_id: str,
    *,
    arcs: list[dict[str, Any]],
    chapter_no: int,
    volume: dict[str, Any] | None,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """现场生成下一幕。真实模型失败直接抛错；只有 fake provider 退回 `fallback_arc`。"""
    from app.services.model_gateway import model_gateway

    last = max(arcs, key=lambda arc: int(arc.get("order_hint") or 0)) if arcs else {}
    detail = (volume or {}).get("completion_detail") or {}
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except json.JSONDecodeError:
            detail = {}
    criteria = list((detail or {}).get("exit_criteria") or [])
    canon = await _recent_canon(session, project_id)

    user_prompt = f"""## 当前卷
- 卷名：{(volume or {}).get('title') or '（未命名）'}
- 舞台：{(detail or {}).get('arena') or '（未登记）'}
- 卷目标：{(volume or {}).get('description') or '（未登记）'}
- 核心冲突：{(detail or {}).get('central_conflict') or '（未登记）'}
- 毕业条件：{'；'.join(criteria) if criteria else '（未登记）'}

## 刚走完的那一幕
- 名字：{last.get('arc_name') or '（未命名）'}
- 目标：{last.get('arc_goal') or ''}
- 位移：{last.get('exit_state_shift') or ''}

## 最近几章的真实结果（按时间顺序）
{chr(10).join('- ' + line for line in canon) if canon else '（还没有定稿章节）'}

## 现在
作者马上要写第 {chapter_no} 章。请给出下一幕的局面。"""

    try:
        response = await model_gateway.chat_completion(
            node="onboarding",
            task_name="幕间生成下一幕 (Arc Grow)",
            messages=[
                {"role": "system", "content": ARC_GROW_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            temperature=0.6,
            max_tokens=4096,
            response_format={"type": "json_object"},
        )
        parsed = getattr(response, "parsed_json", None) or {}
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
        if not isinstance(parsed, dict) or not str(parsed.get("arc_goal") or "").strip():
            raise ValueError("幕间生成没有给出 arc_goal")
    except Exception as exc:  # noqa: BLE001
        # 幕是全书骨架：编一幕出来，后面每一章都建在虚构的台阶上。
        # 真实模型失败就抛错让作者重试，fallback_arc 只留给 fake provider。
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(
                f"幕间生成下一幕失败：{exc}，请重试"
            ) from exc
        logger.warning("volume_state: 现场生成下一幕失败，用确定性兜底：%s", exc)
        return fallback_arc(arcs, volume)

    order = max([int(arc.get("order_hint") or 0) for arc in arcs] or [0]) + 1
    arc_id = _next_arc_id(arcs, order)
    span = parsed.get("soft_span") if isinstance(parsed.get("soft_span"), dict) else {}
    soft_span: dict[str, int] = {}
    for key in ("min_chapters", "max_chapters"):
        try:
            if span.get(key) is not None:
                soft_span[key] = max(1, int(span[key]))
        except (TypeError, ValueError):
            continue
    if not soft_span:
        soft_span = {"min_chapters": 3, "max_chapters": 8}

    return {
        "local_key": arc_id,
        "arc_id": arc_id,
        "arc_name": str(parsed.get("arc_name") or "").strip()[:60] or "下一幕",
        "order_hint": order,
        "current": True,
        "arc_goal": str(parsed.get("arc_goal") or "").strip()[:300],
        "central_tension": str(parsed.get("central_tension") or "").strip()[:300],
        "entry_leverage": [
            str(item).strip()
            for item in (parsed.get("entry_leverage") or [])
            if str(item).strip()
        ][:6],
        "exit_conditions": [
            str(item).strip()
            for item in (parsed.get("exit_conditions") or [])
            if str(item).strip()
        ][:4]
        or ["本幕的对抗出现一个不可逆的结果"],
        "target_threads": [],
        "target_character_arc_stages": [],
        "tone_and_relief_beat": "",
        "exit_state_shift": str(parsed.get("exit_state_shift") or "").strip()[:300],
        "soft_span": soft_span,
        "started_at_chapter": chapter_no,
        "resolved_at_chapter": None,
    }


# ---------------------------------------------------------------------------
# 编排：每章定稿后移动指针
# ---------------------------------------------------------------------------
async def advance_after_chapter(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    arc_met: bool = False,
    arc_evidence: str = "",
    volume_graduated: bool = False,
    volume_evidence: str = "",
    summary: str = "",
    user_id: str | None = None,
) -> dict[str, Any]:
    """一章定稿之后的指针推进。**必须在续排下一章之前调用。**

    顺序：先判封卷，再判换幕。同一章既满足幕退出条件又满足卷毕业条件时，
    直接封卷——先抬一幕再立刻封卷，会留下一个「开了一章就结束」的空幕。

    提前毕业（毕业条件满足但章数低于预算下限）不自动封卷：本卷还太短，
    先补一个收束幕。作者想立刻封卷走 `close_volume(force=True)` 的接口。
    """
    report: dict[str, Any] = {
        "chapter_no": chapter_no,
        "volume_closed": None,
        "next_volume": None,
        "arc_advanced": None,
        "graduation_pending": False,
        "climax_due": False,
    }

    # 封卷 + 抬阶 + 换幕要一起成功或一起失败：只封了卷却没抬下一阶，下一章会
    # 找不到可挂的卷；只换了幕却没封卷，书架上的卷永远停在第 1 卷。
    # 用 ambient 把子调用里的 `transaction()` 变成空操作，最后统一提交。
    async with ambient_transaction(session):
        await _advance_locked(
            session,
            project_id,
            report=report,
            chapter_no=chapter_no,
            arc_met=arc_met,
            arc_evidence=arc_evidence,
            volume_graduated=volume_graduated,
            volume_evidence=volume_evidence,
            summary=summary,
            user_id=user_id,
        )
        await session.commit()
    return report


async def _advance_locked(
    session: AsyncSession,
    project_id: str,
    *,
    report: dict[str, Any],
    chapter_no: int,
    arc_met: bool,
    arc_evidence: str,
    volume_graduated: bool,
    volume_evidence: str,
    summary: str,
    user_id: str | None,
) -> None:
    volume = await active_volume(session, project_id)
    if volume is None:
        volume = await ensure_active_volume(session, project_id, chapter_no=chapter_no)
        if volume is None:
            return

    budget = _budget(volume)
    written = chapters_in_volume(volume, chapter_no)
    too_early = bool(budget.get("min_chapters")) and written < int(budget["min_chapters"])

    # 75% 规则：章数逼近预算上限还没毕业，作者需要知道「这一卷该收尾了」。
    # 这里只报告、不自动改情节——真正把下一幕写成卷末总爆发是导演台的判断，
    # 指针层能做的诚实的事是把这个事实说出来，而不是悄悄替作者决定。
    report["climax_due"] = needs_climax(volume, chapter_no)

    if volume_graduated and not too_early:
        closed = await close_volume(
            session,
            project_id,
            chapter_no=chapter_no,
            summary=summary,
            evidence=volume_evidence,
            next_chapter_no=chapter_no + 1,
        )
        report["volume_closed"] = closed.get("closed")
        report["next_volume"] = closed.get("next")
        if closed.get("next"):
            report["arc_advanced"] = await advance_arc(
                session,
                project_id,
                chapter_no=chapter_no + 1,
                resolved_at_chapter=chapter_no,
                volume=closed.get("next"),
            )
        return

    if volume_graduated and too_early:
        # 毕业条件已满足但这一卷还短：记下来给作者一个「提前封卷」的入口，
        # 同时让下一幕往收束方向写。
        detail = volume.get("completion_detail") or {}
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except json.JSONDecodeError:
                detail = {}
        detail = dict(detail or {})
        detail["graduation_met_at_chapter"] = chapter_no
        detail["graduation_evidence"] = volume_evidence[:300]
        async with transaction(session):
            await session.execute(
                text(
                    "UPDATE goals SET completion_detail = CAST(:detail AS JSONB), "
                    "updated_at = now() WHERE project_id = :pid AND id = :gid"
                ),
                {"pid": project_id, "gid": volume["id"], "detail": json_dumps(detail)},
            )
        report["graduation_pending"] = True

    row = await fetch_one(
        session,
        "SELECT narrative_architecture FROM projects WHERE id = :pid",
        pid=project_id,
    )
    arc = current_arc((row or {}).get("narrative_architecture"))
    if arc_met or arc_is_overlong(arc, chapter_no):
        report["arc_advanced"] = await advance_arc(
            session,
            project_id,
            chapter_no=chapter_no + 1,
            resolved_at_chapter=chapter_no,
            evidence=arc_evidence or ("幕长超过上限，强制收束" if not arc_met else ""),
            volume=volume,
        )


async def committer_context(
    session: AsyncSession, project_id: str
) -> tuple[str, str]:
    """给终稿对账用的两段提示：当前幕的退出条件、当前卷的毕业条件。

    对账模型已经在读整章正文，让它顺手回答「这一幕走完了吗 / 这一卷毕业了吗」
    是零额外成本；反过来再单独发一次调用，既慢又会出现两个模型各说一套。
    """
    row = await fetch_one(
        session,
        "SELECT narrative_architecture FROM projects WHERE id = :pid",
        pid=project_id,
    )
    arc = current_arc((row or {}).get("narrative_architecture"))
    volume = await active_volume(session, project_id)
    detail = (volume or {}).get("completion_detail") or {}
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except json.JSONDecodeError:
            detail = {}

    arc_block = ""
    if arc:
        conditions = [str(item) for item in (arc.get("exit_conditions") or []) if str(item)]
        arc_block = (
            "## 当前幕的退出条件（判断本章是否让这一幕走完）\n"
            f"- 幕名：{arc.get('arc_name') or arc.get('arc_id')}\n"
            f"- 目标：{arc.get('arc_goal') or ''}\n"
            + ("\n".join(f"- 条件 {i}：{c}" for i, c in enumerate(conditions, start=1))
               if conditions
               else "- （这一幕没有登记退出条件）")
            + "\n\n只要**任意一条**条件在本章结束时成立，就算这一幕走完。"
            "本章只是推进、还没到那一步，就判未达成。"
        )

    volume_block = ""
    if volume:
        criteria = [str(item) for item in (detail.get("exit_criteria") or []) if str(item)]
        volume_block = (
            "## 当前卷的毕业条件（判断本章是否让这一卷可以封卷）\n"
            f"- 卷名：{volume.get('title')}\n"
            f"- 舞台：{detail.get('arena') or '（未登记）'}\n"
            f"- 卷目标：{volume.get('description') or ''}\n"
            + ("\n".join(f"- 条件 {i}：{c}" for i, c in enumerate(criteria, start=1))
               if criteria
               else "- （这一卷没有登记毕业条件，一律判未毕业）")
            + "\n\n毕业条件比幕退出条件严格：它是「这一卷可以收尾了」，"
            "不是「这一幕打完了」。拿不准就判未毕业。"
        )
    return arc_block, volume_block
