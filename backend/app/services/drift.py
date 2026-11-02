"""FR-DIR-14 偏航软提示（第二层，可忽略、不拦截）。

判据只有一条：**本轮改动能不能在本章规划里找到落点**。落点指下面任意一条成立——
角色 / 剧情线 / 伏笔的名字出现在规划里，改动后的取值文本出现在规划里，
或改动理由与规划有足够的字面重合（≥ `drift_match_threshold` 字符二元组覆盖）。

判定结果有三种，不是两种：

* `on_plan`：找到落点；
* `off_plan`：有可读文本，但规划里找不到；
* `unverifiable`：**取值根本没有可读文本**（`progress` / `affinity` / `trust` 这类
  数字，`{"level": 3}` 这类只含数字的对象）。数字表示程度，规划原文里不可能出现
  「0.25」这个落点，拿字面匹配去判它必然是「找不到」——那是量具的问题，不是
  作者的改动偏离了。这类条目不进分子也不进分母，与 FR-REN-05 的
  `facts.check_facts` 把它们归入 `unverifiable` 是同一个处置。

只有 `off_plan` 计入比例。比例达到 `settings.drift_ratio` 时给提示，提示里带上
偏离点与规划原文，交给作者判断——`commit_delta` 永不因此抛错。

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


ON_PLAN = "on_plan"
OFF_PLAN = "off_plan"
UNVERIFIABLE = "unverifiable"


def _judge(
    corpus: str,
    item: dict[str, Any],
    *,
    pov_character: str | None,
    label: str | None,
) -> str:
    """一项改动的判定：`on_plan` / `off_plan` / `unverifiable`。

    `label` 是实体自己的名字（角色名、剧情线名、伏笔正文），由调用方预取。
    """
    if not corpus:
        # 没有任何规划可对照（例如空章节），谈不上偏离
        return ON_PLAN
    # 场景视点角色就是这场戏的主角，改他/她本来就在计划之内
    if pov_character and str(item.get("entity_id")) == str(pov_character):
        return ON_PLAN

    needles = fact_needles({"to_value": item.get("to_value")})
    for needle in needles:
        if covers(corpus, needle, threshold=settings.drift_match_threshold):
            return ON_PLAN
    reason = item.get("reason")
    if (
        isinstance(reason, str)
        and reason.strip()
        and covers(corpus, reason, threshold=settings.drift_match_threshold)
    ):
        return ON_PLAN
    # 落点也可以是「被改的这个东西本身就在规划里」：本章规划点到名的角色 /
    # 剧情线 / 伏笔，改它属于计划内。这条一直是本模块文档承诺的判据之一，
    # 但此前只查了取值与理由，`_entity_label()` 查出来的名字只用于展示。
    if label and covers(corpus, str(label), threshold=settings.drift_match_threshold):
        return ON_PLAN

    # 新建实体（entity_id 为空）只能靠名字落进规划里才算计划内
    if item.get("entity_id") is None:
        entity_key = item.get("entity_key")
        if entity_key and covers(
            corpus, str(entity_key), threshold=settings.drift_new_entity_threshold
        ):
            return ON_PLAN
        return OFF_PLAN

    # 取值里没有可读文本（数字 / 只含数字的对象）：字面匹配判不了，不当作偏离。
    if not needles:
        return UNVERIFIABLE
    return OFF_PLAN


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

    # 实体名要参与判定，预取一次按 (entity_type, entity_id) 缓存，避免同一条实体
    # 在一轮里出现两次就查两次库。
    labels: dict[tuple[str, str], str | None] = {}

    points: list[dict[str, Any]] = []
    unverifiable: list[dict[str, Any]] = []
    for item in items:
        cache_key = (item["entity_type"], str(item.get("entity_id") or ""))
        if cache_key not in labels:
            labels[cache_key] = await _entity_label(
                session, project_id, item["entity_type"], item.get("entity_id")
            )
        label = labels[cache_key]
        verdict = _judge(corpus, item, pov_character=pov_character, label=label)
        if verdict == ON_PLAN:
            continue
        if verdict == UNVERIFIABLE:
            unverifiable.append(
                {"entity_type": item["entity_type"], "field": item["field"]}
            )
            continue
        points.append(
            {
                "entity_type": item["entity_type"],
                "entity_label": item.get("entity_key") or label,
                "field": item["field"],
                "to_value": item.get("to_value"),
                "reason": item.get("reason"),
            }
        )

    if not points:
        return None
    # 分母只算「判得了的」条目：数字类取值不进分母，否则每一轮都会被
    # 一条 `thread.progress` 顶到 1/3、2/3，提示就成了每轮必响的噪音。
    judged = len(items) - len(unverifiable)
    ratio = round(len(points) / judged, 3)
    if ratio < settings.drift_ratio:
        return None
    # 小分母上比例没有分辨率：2 项里 1 项就是 0.5，刚好压线。除非全部偏离，
    # 否则要求至少 `drift_min_off_plan` 条，免得「1 条真偏离 + 1 条别的」被
    # 算成「一半都在规划外」。
    if (
        judged < settings.drift_min_items
        and len(points) < settings.drift_min_off_plan
        and ratio < 1.0
    ):
        return None
    return {
        "chapter_id": chapter_id,
        "summary": summary,
        "item_count": len(items),
        "judged_count": judged,
        "unverifiable_count": len(unverifiable),
        "off_plan_count": len(points),
        "off_plan_ratio": ratio,
        "threshold": settings.drift_ratio,
        "points": points,
        "unverifiable": unverifiable,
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
