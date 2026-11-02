"""Product analytics event stream (PRD 1.5 / SYSTEM_ARCHITECTURE §10).

`analytics_events` existed in the schema from day one but nothing ever wrote to
it, which made adoption rate / re-roll rate / retention unmeasurable.

Two write modes:

* ``record_event(...)`` — joins the caller's transaction, so a rolled back
  action never leaves a phantom event. Use it inside a ``transaction(session)``
  block.
* ``record_event(..., commit=True)`` — opens its own transaction. Use it after
  a workflow that already committed (``commit_delta``, ``finalize_chapter``…)
  where the event describes an action that is already durable.

Canonical event names (keep in sync with SYSTEM_ARCHITECTURE §10):
``option_shown`` / ``option_chosen`` / ``option_rerolled`` / ``custom_input`` /
``chapter_finalized`` / ``rollback_executed`` / ``drift_hint_shown`` /
``drift_hint_ignored`` / ``round_started`` / ``round_committed`` /
``option_previewed``.

`round_started` / `round_committed` 让成本与进度按**推进轮**归属，而不是按
「生成过几次选项」归属——后者会把一次提交算成三轮（评审 §2.4）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.common import json_dumps, transaction

EVENT_TYPES = frozenset(
    {
        "option_shown",
        "option_chosen",
        "option_rerolled",
        "custom_input",
        "chapter_finalized",
        "rollback_executed",
        # FR-DIR-14 偏航软提示：提示过几次、被忽略几次必须可统计
        "drift_hint_shown",
        "drift_hint_ignored",
        # 导演台按「推进轮」归属成本与进度（D6）
        "round_started",
        "round_committed",
        "option_previewed",
        # 后台渲染被作者主动终止：终止率是「渲染体验」的直接指标
        "render_cancelled",
    }
)


async def _insert(
    session: AsyncSession,
    *,
    event_type: str,
    user_id: str | None,
    project_id: str | None,
    payload: dict[str, Any] | None,
) -> None:
    await session.execute(
        text(
            """
            INSERT INTO analytics_events (user_id, project_id, event_type, payload)
            VALUES (:uid, :pid, :etype, CAST(:payload AS JSONB))
            """
        ),
        {
            "uid": user_id,
            "pid": project_id,
            "etype": event_type,
            "payload": json_dumps(payload or {}),
        },
    )


async def record_event(
    session: AsyncSession,
    *,
    event_type: str,
    user_id: str | None = None,
    project_id: str | None = None,
    payload: dict[str, Any] | None = None,
    commit: bool = False,
) -> None:
    if commit:
        async with transaction(session):
            await _insert(
                session,
                event_type=event_type,
                user_id=user_id,
                project_id=project_id,
                payload=payload,
            )
        return
    await _insert(
        session,
        event_type=event_type,
        user_id=user_id,
        project_id=project_id,
        payload=payload,
    )
