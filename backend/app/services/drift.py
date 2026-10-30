"""FR-DIR-14 偏航软提示（第二层，可忽略、不拦截）。

判据只有一条：**本轮改动能不能在本章规划里找到落点**。落点指下面任意一条成立——
角色 / 剧情线 / 伏笔的名字出现在规划里，改动后的取值文本出现在规划里，
或改动理由与规划有足够的字面重合（≥ `drift_match_threshold` 字符二元组覆盖）。

找不到落点的改动就是「偏离点」。命中比例达到 `settings.drift_ratio` 时给提示，
提示里带上偏离点与规划原文，交给作者判断——`commit_delta` 永不因此抛错。

留痕走 `analytics_events`：`drift_hint_shown`（提交时）与
`drift_hint_ignored`（作者点「忽略」时）。这两个事件的比值就是标定阈值的唯一
依据：忽略率长期偏高说明阈值太松（提示太多），长期接近 0 说明太紧（该提示的
没提示）。标定流程见 docs/architecture/DECISIONS.md ADR-018。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import NotFound
from app.db.session import fetch_all, fetch_one
from app.services.analytics import record_event
from app.services.facts import covers, fact_needles, normalize

# 阈值全部来自 settings（drift_ratio / drift_match_threshold /
# drift_new_entity_threshold），本模块不留第二份默认值——两个默认值就是两次漂移。

_ENTITY_NAME_SQL = {
    "character": "SELECT name AS label FROM characters WHERE project_id = :pid AND id = :eid",
    "relationship": None,
    "thread": "SELECT name AS label FROM plot_threads WHERE project_id = :pid AND id = :eid",
    "foreshadow": "SELECT content AS label FROM foreshadows WHERE project_id = :pid AND id = :eid",
    "goal": "SELECT title AS label FROM goals WHERE project_id = :pid AND id = :eid",
    "item_holding": (
        "SELECT i.name AS label FROM item_holdings h "
        "JOIN items i ON i.id = h.item_id "
        "WHERE h.project_id = :pid AND h.id = :eid"
    ),
}


async def _plan_reference(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any]:
    """本章规划原文：must_happen / 场景目标 / 拍子摘要 / 规划钩子。"""
    goal = await fetch_one(
        session,
        """
        SELECT g.must_happen, g.promised_payoff, g.title
        FROM chapters c LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    scenes = await fetch_all(
        session,
        "SELECT seq, goal_text, conflict, summary FROM scenes "
        "WHERE project_id = :pid AND chapter_id = :cid ORDER BY seq",
        pid=project_id,
        cid=chapter_id,
    )
    beats = await fetch_all(
        session,
        "SELECT seq, beat_type, delta_summary FROM beats "
        "WHERE project_id = :pid AND chapter_id = :cid ORDER BY seq",
        pid=project_id,
        cid=chapter_id,
    )
    must_happen = (goal or {}).get("must_happen") or []
    if isinstance(must_happen, str):
        must_happen = [must_happen]
    return {
        "must_happen": [str(item) for item in must_happen],
        "promised_payoff": (goal or {}).get("promised_payoff"),
        "scene_goals": [row.get("goal_text") or "" for row in scenes],
        "scene_summaries": [row.get("summary") or "" for row in scenes],
        "beat_summaries": [
            f"{row.get('beat_type')}：{row.get('delta_summary') or ''}" for row in beats
        ],
    }


def _corpus(reference: dict[str, Any]) -> str:
    parts: list[str] = []
    parts.extend(reference.get("must_happen") or [])
    parts.append(reference.get("promised_payoff") or "")
    parts.extend(reference.get("scene_goals") or [])
    parts.extend(reference.get("scene_summaries") or [])
    parts.extend(reference.get("beat_summaries") or [])
    return normalize(" ".join(part for part in parts if part))


async def _entity_label(
    session: AsyncSession, project_id: str, entity_type: str, entity_id: str | None
) -> str | None:
    sql = _ENTITY_NAME_SQL.get(entity_type)
    if not sql or not entity_id:
        return None
    row = await fetch_one(session, sql, pid=project_id, eid=entity_id)
    return (row or {}).get("label")


async def _is_on_plan(
    session: AsyncSession,
    project_id: str,
    corpus: str,
    item: dict[str, Any],
    pov_character: str | None,
) -> bool:
    if not corpus:
        # 没有任何规划可对照（例如空章节），谈不上偏离
        return True
    # 场景视点角色就是这场戏的主角，改他/她本来就在计划之内
    if pov_character and item.get("entity_id") == pov_character:
        return True
    for needle in fact_needles({"to_value": item.get("to_value")}):
        if covers(corpus, needle, threshold=settings.drift_match_threshold):
            return True
    reason = item.get("reason")
    if isinstance(reason, str) and reason.strip() and covers(
        corpus, reason, threshold=settings.drift_match_threshold
    ):
        return True
    # 新建实体（entity_id 为空）只能靠名字落进规划里才算计划内
    if item.get("entity_id") is None:
        label = item.get("entity_key")
        return bool(label) and covers(
            corpus, str(label), threshold=settings.drift_new_entity_threshold
        )
    return False


async def _scene_pov(
    session: AsyncSession, project_id: str, chapter_id: str, scene_id: str | None
) -> str | None:
    if scene_id:
        row = await fetch_one(
            session,
            "SELECT pov_character FROM scenes WHERE project_id = :pid AND id = :sid",
            pid=project_id,
            sid=scene_id,
        )
    else:
        row = await fetch_one(
            session,
            "SELECT pov_character FROM scenes WHERE project_id = :pid AND chapter_id = :cid "
            "ORDER BY seq LIMIT 1",
            pid=project_id,
            cid=chapter_id,
        )
    pov = (row or {}).get("pov_character")
    return str(pov) if pov else None


async def detect_drift(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    items: list[dict[str, Any]],
    summary: str,
    scene_id: str | None = None,
) -> dict[str, Any] | None:
    """本轮 Delta 相对本章规划的偏离提示；没有明显偏离时返回 None。"""
    if not items:
        return None
    reference = await _plan_reference(session, project_id, chapter_id)
    corpus = _corpus(reference)
    if not corpus:
        return None
    pov_character = await _scene_pov(session, project_id, chapter_id, scene_id)

    points: list[dict[str, Any]] = []
    for item in items:
        if await _is_on_plan(session, project_id, corpus, item, pov_character):
            continue
        label = item.get("entity_key") or await _entity_label(
            session, project_id, item["entity_type"], item.get("entity_id")
        )
        points.append(
            {
                "entity_type": item["entity_type"],
                "entity_label": label,
                "field": item["field"],
                "to_value": item.get("to_value"),
                "reason": item.get("reason"),
            }
        )

    if not points:
        return None
    ratio = round(len(points) / len(items), 3)
    if ratio < settings.drift_ratio:
        return None
    return {
        "chapter_id": chapter_id,
        "summary": summary,
        "item_count": len(items),
        "off_plan_count": len(points),
        "off_plan_ratio": ratio,
        "threshold": settings.drift_ratio,
        "points": points,
        "plan_reference": reference,
        "ignorable": True,
    }


async def ignore_drift(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    user_id: str,
    state_version: int,
    note: str = "",
) -> dict[str, Any]:
    """记录「作者看到了提示并选择继续」。提示本身不改变任何状态。"""
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    await record_event(
        session,
        event_type="drift_hint_ignored",
        user_id=user_id,
        project_id=project_id,
        payload={
            "chapter_id": chapter_id,
            "chapter_no": chapter.get("chapter_no"),
            "state_version": state_version,
            "note": note,
        },
        commit=True,
    )
    return {
        "ignored": True,
        "chapter_id": chapter_id,
        "state_version": state_version,
    }
