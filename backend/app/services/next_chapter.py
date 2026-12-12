"""下一章的局面卡：上一章结算提交后，按**实际发生的事**现场排。

## 为什么必须在这里排，而不是建书时排

建书期预排三章，等于让第 2、3 章对着「以为会发生」的剧情写：CH01 的局面卡说
「钻出石缝」，CH02 的要素却按「被压在楼板下」设计——作者在第 1 章怎么选都不算数。
章末结算之后才排，CH02 吃到的是 CH01 的 Canon（人在哪、丢了什么、谁看见了什么），
跨章穿帮从根上消失。

## 一条原则：只追加，不改历史

新章写进新的 `plan_versions` 版本（`is_current` 指向它，快照里带上上一版 id），
`chapters` / `goals` 只插一行，不碰任何已有章节。原因是这些行被
`chapter_versions` / `state_snapshots` / `delta_items` 引用着——改历史行的章号或
标题，回滚链就对不上了。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one
from app.schemas.arc_blueprint import ChapterBlueprint
from app.services import craft, length
from app.services.common import json_dumps

logger = logging.getLogger("noveldirector.next_chapter")

__all__ = ["ensure_next_chapter"]


def _slug_title(raw: Any) -> str:
    text_value = str(raw or "").strip()
    return text_value or "未命名章节"


async def _next_open_chapter(session: AsyncSession, project_id: str) -> dict[str, Any] | None:
    """第一个还没开始写的章（`outlined`，且没有正文版本）。"""
    return await fetch_one(
        session,
        """
        SELECT c.id, c.chapter_no, c.status, c.title
          FROM chapters c
         WHERE c.project_id = :pid
           AND c.status = 'outlined'
         ORDER BY c.chapter_no
         LIMIT 1
        """,
        pid=project_id,
    )


async def _counts(session: AsyncSession, project_id: str) -> tuple[int, int]:
    row = await fetch_one(
        session,
        """
        SELECT COUNT(*) AS total,
               COUNT(*) FILTER (
                   WHERE status IN ('finalized', 'published')
               ) AS done
          FROM chapters
         WHERE project_id = :pid
        """,
        pid=project_id,
    ) or {}
    return int(row.get("total") or 0), int(row.get("done") or 0)


async def ensure_next_chapter(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    allow_growth: bool = True,
) -> dict[str, Any]:
    """保证「下一章」存在，返回 `{created, chapter_id, chapter_no, source}`。

    调用时机：导演台打开当前章时、以及上一章结算提交之后。两种情况都要能回答
    「下一章在哪」——否则建书只排了一章的书，写完 CH01 就无路可走。

    建章路径：
    * 已经计划过、只是还没开始写的章（`outlined`）直接返回；
    * 否则现场排下一章：调蓝图生成器（当前幕、只看**实际状态**），写一行
      `chapters(status='directing')`、一行 chapter goal、一版新 `plan_versions`。
      生成失败**不阻断**——只是没有下一章，作者可以在书架手动规划卷结构补上。
      但失败原因要写进返回值，不能静默。
    """
    existing = await _next_open_chapter(session, project_id)
    if existing:
        return {
            "created": False,
            "chapter_id": str(existing["id"]),
            "chapter_no": int(existing["chapter_no"]),
            "source": "planned",
        }

    if not allow_growth:
        return {"created": False, "chapter_id": None, "chapter_no": None, "source": "none"}

    total, done = await _counts(session, project_id)
    if total == 0 or done < total:
        # 还有没定稿的章：不新排——「下一章」就是当前这一章
        return {"created": False, "chapter_id": None, "chapter_no": None, "source": "in_flight"}

    next_no = int(total) + 1
    project = await fetch_one(
        session,
        """
        SELECT p.id, p.title, p.genre_primary, p.platform_id, p.setup_state,
               p.narrative_architecture, p.current_plan_version_id,
               p.chapter_word_target, p.pressure_canon
          FROM projects p
         WHERE p.id = :pid
        """,
        pid=project_id,
    )
    if not project:
        return {"created": False, "chapter_id": None, "chapter_no": None, "source": "missing"}

    # 1. 现场排下一章的局面卡（只出当前章）
    from app.services.arc_blueprint import generate_arc_blueprint_v3
    from app.services.director_v3 import resolve_active_arc

    architecture = project.get("narrative_architecture") or {}
    # 幕不带章号：只能按 `current=true` 找。找不到（旧项目架构已清空）才退回 arc_01。
    active_arc = resolve_active_arc(architecture, 0)
    target_arc_id = str((active_arc or {}).get("arc_id") or "arc_01")
    # 上一章结算后的真实状态才是这一章的局面起点：人还在哪、丢了什么、谁盯上了他，
    # 全在这里。不吃它，新章的局面卡就只是「架构说要发生的事」，而不是「已经发生的事」。
    from app.services.chapter_execution import _load_or_init_runtime_state

    runtime_state, bible_doc, contract_doc, _arch = await _load_or_init_runtime_state(
        session, project_id, user_id=user_id, chapter_no=next_no
    )
    starting_state = (
        runtime_state.model_dump(mode="json")
        if hasattr(runtime_state, "model_dump")
        else runtime_state
    )
    try:
        blueprint = await generate_arc_blueprint_v3(
            session=session,
            kernel={},
            bible=bible_doc or {},
            genesis=starting_state,
            contract=contract_doc or {},
            architecture=architecture,
            starting_state=starting_state,
            target_arc_id=target_arc_id,
            chapter_word_target=int(project.get("chapter_word_target") or 2500),
            platform_id=project.get("platform_id"),
            only_current=True,
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001 - 排不出来不该把当前操作拖垮
        logger.warning("next_chapter: 下一章局面卡生成失败：%s", exc)
        return {
            "created": False,
            "chapter_id": None,
            "chapter_no": None,
            "source": "generation_failed",
            "error": str(getattr(exc, "message", "") or exc),
        }

    if not blueprint.chapters:
        return {
            "created": False,
            "chapter_id": None,
            "chapter_no": None,
            "source": "generation_failed",
            "error": "蓝图生成器没有给出任何章节",
        }

    bp = blueprint.chapters[0]
    # 章号一律由位置决定：蓝图里的 `chapter_no` 是幕内的章序，不是全书章号。
    chapter_title = _slug_title(bp.working_title if hasattr(bp, "working_title") else None)

    preset_row = await fetch_one(
        session,
        "SELECT length_preset FROM chapters WHERE project_id = :pid "
        "ORDER BY chapter_no DESC LIMIT 1",
        pid=project_id,
    )
    preset = length.normalize_preset((preset_row or {}).get("length_preset") or length.DEFAULT_PRESET)

    volume = await fetch_one(
        session,
        "SELECT id, title FROM goals WHERE project_id = :pid AND level = 'volume' "
        "ORDER BY ref_no LIMIT 1",
        pid=project_id,
    )

    pov = await fetch_one(
        session,
        "SELECT id FROM characters WHERE project_id = :pid "
        "AND role IN ('protagonist', 'deuteragonist') "
        "ORDER BY CASE role WHEN 'protagonist' THEN 0 ELSE 1 END, created_at LIMIT 1",
        pid=project_id,
    )

    payload = bp.model_dump(mode="json")
    payload.update({"chapter_no": next_no, "title": chapter_title})
    hook_type = craft.infer_hook_type({**payload, "chapter_no": next_no})

    goal = await fetch_one(
        session,
        """
        INSERT INTO goals
            (project_id, parent_id, level, ref_no, title, description,
             must_happen, promised_payoff, hook_type, structural_completion,
             status, plan_version_id)
        VALUES
            (:pid, :parent, 'chapter', :no, :title, :description,
             CAST(:must AS JSONB), :payoff, :hook, 0, 'active', :plan)
        RETURNING id
        """,
        pid=project_id,
        parent=(volume or {}).get("id"),
        no=next_no,
        title=chapter_title,
        description=bp.chapter_goal,
        must=json_dumps([bp.chapter_goal]),
        payoff=bp.exit_hook.hook_target,
        hook=hook_type,
        plan=project.get("current_plan_version_id"),
    )

    chapter = await fetch_one(
        session,
        """
        INSERT INTO chapters
            (project_id, chapter_no, title, goal_id, status, pov_character,
             word_count, state_version_before, state_version_after, recap,
             plan_version_id, length_preset)
        VALUES
            (:pid, :no, :title, :goal, 'directing', :pov, 0, 0, 0, :recap,
             :plan, :preset)
        RETURNING id
        """,
        pid=project_id,
        no=next_no,
        title=chapter_title,
        goal=(goal or {}).get("id"),
        pov=(pov or {}).get("id"),
        recap=bp.chapter_goal,
        plan=project.get("current_plan_version_id"),
        preset=preset,
    )
    chapter_id = str((chapter or {}).get("id") or "")

    # 2. 只追加：新 plan_versions 版本带上一章这一条，旧版本作为后向指针保留。
    current_plan = project.get("current_plan_version_id")
    snapshot = await fetch_one(
        session,
        "SELECT plan_snapshot FROM plan_versions WHERE id = :id",
        id=current_plan,
    )
    previous_snapshot: dict[str, Any] = {}
    if snapshot and isinstance(snapshot.get("plan_snapshot"), dict):
        previous_snapshot = dict(snapshot["plan_snapshot"])
    previous_snapshot["chapters"] = [
        *(previous_snapshot.get("chapters") or []),
        payload,
    ]
    previous_snapshot["volume_title"] = (volume or {}).get("title") or previous_snapshot.get(
        "volume_title"
    )
    previous_snapshot["volume_goal"] = previous_snapshot.get(
        "volume_goal"
    ) or blueprint.arc_summary

    await session.execute(
        text(
            """
            INSERT INTO plan_versions
                (project_id, version, kind, plan_snapshot, note, is_current)
            VALUES (
                :pid,
                COALESCE((SELECT MAX(version) FROM plan_versions WHERE project_id = :pid), 0) + 1,
                'chapter_append', CAST(:snapshot AS JSONB), :note, FALSE
            )
            """
        ),
        {
            "pid": project_id,
            "snapshot": json_dumps(previous_snapshot),
            "note": f"导演台续排：第 {next_no} 章局面卡",
        },
    )
    await session.execute(
        text("UPDATE plan_versions SET is_current = FALSE WHERE project_id = :pid"),
        {"pid": project_id},
    )
    await session.execute(
        text(
            "UPDATE plan_versions SET is_current = TRUE WHERE project_id = :pid "
            "AND version = (SELECT MAX(version) FROM plan_versions WHERE project_id = :pid)"
        ),
        {"pid": project_id},
    )
    await session.execute(
        text("UPDATE projects SET current_plan_version_id = "
             "(SELECT id FROM plan_versions WHERE project_id = :pid AND is_current), "
             "updated_at = now() WHERE id = :pid"),
        {"pid": project_id},
    )
    await session.commit()

    return {
        "created": True,
        "chapter_id": chapter_id,
        "chapter_no": next_no,
        "source": "generated",
        "title": chapter_title,
    }
