"""Narrative State：叙事进度与评估信号。

方案 §10.2 的定位很明确：它是**派生信号**，不改变客观事实，也永远不能阻断
Canon Commit。此前这张表存在但没有任何代码引用，Director 上下文里也没有
节奏、悬念、兑现进度这些信号——作者只能靠感觉。

本模块先实现三条规则型信号（不依赖模型、可复现）：
- 线索停滞：一条线索多久没有推进；
- 承诺兑现：伏笔窗口是否逾期、还有多少未兑现；
- 人物缺席：主要人物多少章没有出场。

信号带 `confidence` 与 `state_version`；语义类信号（reviewer/derived）留空
confidence 表示「不是确定性结论」，不参与任何阻断。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps


async def _current_chapter_no(session: AsyncSession, project_id: str) -> int:
    row = await fetch_one(
        session,
        "SELECT COALESCE(MAX(chapter_no), 0) AS n FROM chapters WHERE project_id = :pid",
        pid=project_id,
    )
    max_chapter = int((row or {}).get("n") or 0)
    row = await fetch_one(
        session,
        "SELECT COALESCE(MAX(chapter_no), 0) AS n FROM canon_events "
        "WHERE project_id = :pid AND status = 'committed'",
        pid=project_id,
    )
    return max(max_chapter, int((row or {}).get("n") or 0))


async def recompute(
    session: AsyncSession, project_id: str, *, state_version: int | None = None
) -> list[dict[str, Any]]:
    """重算并落盘当前状态版本的信号。失败只影响看板，不影响事实。"""
    version = int(
        state_version
        if state_version is not None
        else (
            (
                await fetch_one(
                    session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
                )
                or {}
            ).get("state_version")
            or 0
        )
    )
    chapter_no = await _current_chapter_no(session, project_id)
    signals: list[dict[str, Any]] = []

    threads = await fetch_all(
        session,
        "SELECT id, name, state, progress, promised_payoff_chapter FROM plot_threads "
        "WHERE project_id = :pid",
        pid=project_id,
    )
    for thread in threads:
        last = await fetch_one(
            session,
            """
            SELECT MAX(c.chapter_no) AS n
            FROM canon_events e
            JOIN chapters c ON c.id = e.chapter_id
            WHERE e.project_id = :pid AND e.status = 'committed'
              AND (e.description ILIKE :name OR e.participants::text ILIKE :name)
            """,
            pid=project_id,
            name=f"%{str(thread['name'])[:40]}%",
        )
        last_chapter = int((last or {}).get("n") or 0)
        stagnation = max(0, chapter_no - last_chapter) if last_chapter else chapter_no
        signals.append(
            {
                "kind": "thread_progress",
                "subject_type": "thread",
                "subject_id": str(thread["id"]),
                "value": {
                    "name": thread["name"],
                    "state": thread["state"],
                    "progress": float(thread["progress"] or 0),
                    "last_progress_chapter": last_chapter,
                    "stagnation_chapters": stagnation,
                },
                "source": "rule",
                "confidence": None,
            }
        )
        if stagnation >= 8 and thread["state"] in {"open", "advancing"}:
            signals.append(
                {
                    "kind": "pacing",
                    "subject_type": "thread",
                    "subject_id": str(thread["id"]),
                    "value": {
                        "metric": "thread_stagnation",
                        "stagnation_chapters": stagnation,
                        "threshold": 8,
                        "severity": "warning",
                    },
                    "source": "rule",
                    "confidence": None,
                }
            )

    foreshadows = await fetch_all(
        session,
        "SELECT id, content, state, reveal_window_start, reveal_window_end, importance "
        "FROM foreshadows WHERE project_id = :pid",
        pid=project_id,
    )
    open_states = {"planned", "planted", "reinforced", "misdirected"}
    open_count = sum(1 for row in foreshadows if row["state"] in open_states)
    overdue = [
        row
        for row in foreshadows
        if row["state"] in open_states
        and row["reveal_window_end"]
        and chapter_no > int(row["reveal_window_end"])
    ]
    signals.append(
        {
            "kind": "promise_status",
            "subject_type": "project",
            "subject_id": None,
            "value": {
                "open_foreshadows": open_count,
                "overdue": len(overdue),
                "overdue_ids": [str(row["id"]) for row in overdue[:20]],
            },
            "source": "rule",
            "confidence": None,
        }
    )

    characters = await fetch_all(
        session,
        "SELECT id, name, role, first_chapter FROM characters WHERE project_id = :pid",
        pid=project_id,
    )
    for character in characters:
        if character["role"] not in {"protagonist", "deuteragonist", "antagonist"}:
            continue
        last = await fetch_one(
            session,
            """
            SELECT MAX(chapter_no) AS n FROM canon_events
            WHERE project_id = :pid AND status = 'committed'
              AND participants::text ILIKE :name
            """,
            pid=project_id,
            name=f"%{character['id']!s}%",
        )
        last_chapter = int((last or {}).get("n") or 0)
        absent = chapter_no - last_chapter if last_chapter else chapter_no
        signals.append(
            {
                "kind": "spotlight",
                "subject_type": "character",
                "subject_id": str(character["id"]),
                "value": {
                    "name": character["name"],
                    "last_appearance_chapter": last_chapter,
                    "chapters_since_appearance": absent,
                },
                "source": "rule",
                "confidence": None,
            }
        )

    for signal in signals:
        await session.execute(
            text(
                """
                INSERT INTO narrative_state_entries
                    (project_id, kind, subject_type, subject_id, value, source,
                     confidence, state_version)
                VALUES (:pid, :kind, :stype, :sid, CAST(:value AS JSONB), :source,
                        :confidence, :version)
                ON CONFLICT (project_id, kind, subject_type, subject_id, state_version)
                DO UPDATE SET value = EXCLUDED.value, computed_at = now()
                """
            ),
            {
                "pid": project_id,
                "kind": signal["kind"],
                "stype": signal["subject_type"],
                "sid": signal["subject_id"],
                "value": json_dumps(signal["value"]),
                "source": signal["source"],
                "confidence": signal["confidence"],
                "version": version,
            },
        )
    await session.commit()
    return signals


async def snapshot(session: AsyncSession, project_id: str) -> dict[str, Any]:
    rows = await fetch_all(
        session,
        """
        SELECT kind, subject_type, subject_id, value, source, confidence,
               state_version, computed_at
        FROM narrative_state_entries
        WHERE project_id = :pid
          AND state_version = (
              SELECT COALESCE(MAX(state_version), 0) FROM narrative_state_entries
              WHERE project_id = :pid
          )
        ORDER BY kind, subject_type
        """,
        pid=project_id,
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["kind"], []).append(
            {
                "subject_type": row["subject_type"],
                "subject_id": str(row["subject_id"] or ""),
                "value": row["value"],
                "source": row["source"],
                "confidence": float(row["confidence"]) if row["confidence"] is not None else None,
                "state_version": int(row["state_version"]),
            }
        )
    return {
        "state_version": int(rows[0]["state_version"]) if rows else 0,
        "signals": grouped,
        "blocking": False,  # 结构性声明：叙事信号永远不阻断提交
    }
