"""章节草稿区的持久检查点。

草稿区在引导过程中由 `_EXECUTION_STATE_CACHE`（进程内 dict）承载。进程一重启，
这份草稿就没了：时钟回到满格、打过的牌重新亮起、已发现线索全部丢失，作者只能
从第 1 拍重来。

沙盒级别的时钟与线索现在天天要跨章存活，草稿也天天要跨重启存活，于是把草稿区
落进 `chapters.annotations`：**候选稿**（`checkpoint`），不是权威状态。
定稿时还会写一份 `final`，用来在收尾失败后恢复现场，而不是被一份半成品覆盖掉。

为什么不用 `chapter_versions`：那张表存的是**作者保存过的正文版本**，每一行都会
出现在版本历史里。中途每拍存一次草稿，等于给正文塞进一串没人看过的半截稿。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one

logger = logging.getLogger("noveldirector.chapter_draft")


async def load(ctx: dict[str, Any], session: AsyncSession | None, chapter_id: str) -> None:
    """把库里的草稿灌回 ctx；没有就不动。已持久化的内容永远优先于空缓存。"""
    if session is None or not chapter_id:
        return
    row = await fetch_one(
        session,
        "SELECT annotations FROM chapters WHERE id = :cid",
        cid=chapter_id,
    )
    annotations = (row or {}).get("annotations") or {}
    checkpoint = annotations.get("checkpoint") if isinstance(annotations, dict) else None
    if not isinstance(checkpoint, dict) or not checkpoint:
        return
    # 只补缺，不覆盖：调用方可能已经按更权威的来源（例如定稿快照）填过状态。
    for key in (
        "runtime_state",
        "current_options",
        "options_batch_id",
        "turn_history",
        "full_prose",
        "scene_summaries",
        "prose_rendered",
        "beats",
        "chapter_strategy",
        "chapter_pressure_view",
        "_chapter_pressure_state",
        "anchor_pool",
        "strategy_options",
        "strategy_source",
        "current_turn",
        "completed_turn",
        "_used_strategy_set",
        "review_result",
        "gate_detail",
        "editor_result",
        "refine_result",
        "reconciliation_result",
    ):
        if key in checkpoint and ctx.get(key) in (None, "", [], {}):
            value = checkpoint[key]
            if key == "runtime_state" and isinstance(value, dict):
                from app.schemas.runtime_state import RuntimeStateV2

                try:
                    value = RuntimeStateV2.model_validate(value)
                except Exception:  # noqa: BLE001
                    logger.warning("draft: 草稿里的运行时状态无法解析，忽略")
                    continue
            ctx[key] = value


def snapshot(ctx: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """从 ctx 挑出定稿现场该持久化的字段（权威状态的备份，不是候选稿）。"""
    runtime_state = ctx.get("runtime_state")
    payload: dict[str, Any] = {
        "final": {
            "runtime_state": (
                runtime_state.model_dump(mode="json")
                if hasattr(runtime_state, "model_dump")
                else runtime_state
            ),
            "full_prose": ctx.get("full_prose") or "",
            "turn_history": [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                for item in ctx.get("turn_history") or []
            ],
            "current_turn": ctx.get("current_turn"),
            "scene_summaries": ctx.get("scene_summaries") or [],
            "prose_rendered": bool(ctx.get("prose_rendered", True)),
            "chapter_strategy": ctx.get("chapter_strategy"),
            "anchor_pool": ctx.get("anchor_pool") or [],
            "strategy_source": ctx.get("strategy_source") or "derived",
            "beats": ctx.get("beats") or [],
            "gate_detail": ctx.get("gate_detail"),
            "chapter_snapshot": ctx.get("chapter_snapshot"),
            **extra,
        }
    }
    return payload


async def save_final(
    session: AsyncSession | None,
    project_id: str,
    chapter_id: str,
    ctx: dict[str, Any],
) -> None:
    """写定稿现场，并**清掉候选稿检查点**。调用方负责事务边界。

    这里的 `- 'checkpoint'` 不是清理癖：`load()` 只认 `checkpoint`，定稿后不清，
    重新打开这一章会把「定稿前最后一拍的三个候选方案」灌回 ctx，作者在已完成的
    章节里又看到三个可以再选的方案。所以这两件事必须一起做——写 final 的同时
    把 checkpoint 删掉。

    参数顺序与 `persist()` 一致（session 在前），因为两者都是「写库」而不是
    「读进 ctx」；`load()` 那种 ctx 在前的签名只用于读。`project_id` 目前不参与
    SQL，留着是为了让三个入口同形，调用点不必记两套顺序。
    """
    if session is None or not chapter_id:
        return
    payload = snapshot(ctx, {})["final"]
    await session.execute(
        text(
            "UPDATE chapters SET annotations = "
            "jsonb_set(COALESCE(annotations, '{}'::jsonb), '{final}', "
            "CAST(:final AS jsonb), true) - 'checkpoint' "
            "WHERE id = :cid"
        ),
        {"cid": chapter_id, "final": _dump(payload)},
    )
    await session.commit()


def _dump(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


async def persist(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    payload: dict[str, Any],
    *,
    commit: bool = True,
) -> None:
    """把一份断点载荷写进 `chapters.annotations.checkpoint`（不写 final）。

    载荷形状与 `chapter_execution_checkpoints.state` 一致：同一份东西两个读者，
    不另造格式。
    """
    await session.execute(
        text(
            "UPDATE chapters SET annotations = jsonb_set("
            "COALESCE(annotations, '{}'::jsonb), '{checkpoint}', "
            "CAST(:cp AS jsonb), true) WHERE id = :cid"
        ),
        {"cid": chapter_id, "cp": _dump(payload)},
    )
    if commit:
        await session.commit()


__all__ = ["load", "persist", "save_final", "snapshot"]
