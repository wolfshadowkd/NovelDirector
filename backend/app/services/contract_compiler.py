from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_one
from app.services import contract as contract_service
from app.services import kernel as kernel_service
from app.services import narrative_arcs

logger = logging.getLogger("noveldirector.contract_compiler")


def _kernel_text(value: Any, *path: str) -> str:
    """从 Kernel 文档里按路径取一个纯值字段的文本；取不到给空串。

    Kernel 的字段直接是业务值（§6.1）；编译基线只关心它到底说了什么。
    旧文档的三段式 `{value, status, source}` 仍兼容：被否决或未知的字段不算数，
    作者明确否定的方向不该变成读者承诺。
    """
    node: Any = value
    for key in path:
        if not isinstance(node, dict):
            return ""
        node = node.get(key)
    if isinstance(node, dict) and {"value", "status"} <= set(node):
        if str(node.get("status") or "").strip() in ("unknown", "rejected"):
            return ""
        node = node.get("value")
    return str(node or "").strip()



async def compile_baseline_v0(
    session: AsyncSession,
    project_id: str,
) -> dict[str, Any]:
    """阶段一编译：生成 Baseline Contract v0（世界底层硬不变量 + 核心人物铁律 + 题材底线）。"""
    project = await fetch_one(
        session,
        """
        SELECT id, title, genre_primary, platform_id, state_version
        FROM projects WHERE id = :pid
        """,
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    # 获取当前内核（Reader Promises 等）
    kernel_data = await kernel_service.current_kernel(session, project_id)
    kernel = kernel_data.get("kernel") or {}

    # 查阅当前圣经规则
    contract_data = await contract_service.current_contract(session, project_id)
    bible_rules = contract_data.get("rules") or []

    # 归纳四级分类
    hard_invariants: list[dict[str, Any]] = []
    character_constraints: list[dict[str, Any]] = []
    soft_preferences: list[dict[str, Any]] = []

    for r in bible_rules:
        layer = r.get("layer") or contract_service.HARD
        category = r.get("category") or contract_service.CATEGORY_WORLD
        if layer == contract_service.HARD:
            hard_invariants.append(
                {
                    "rule_id": str(r.get("id")),
                    "name": r.get("name"),
                    "judge": r.get("judge"),
                    "content": r.get("content"),
                }
            )
        elif category == contract_service.CATEGORY_BEHAVIOR:
            character_constraints.append(
                {
                    "rule_id": str(r.get("id")),
                    "name": r.get("name"),
                    "layer": layer,
                    "content": r.get("content"),
                }
            )
        else:
            soft_preferences.append(
                {
                    "rule_id": str(r.get("id")),
                    "name": r.get("name"),
                    "layer": layer,
                    "content": r.get("content"),
                }
            )

    reader_promise_text = _kernel_text(kernel, "reader_promise", "core_experience")
    emotional_arc = _kernel_text(kernel, "reader_promise", "emotional_arc")
    reader_promises = [
        part for part in (reader_promise_text, emotional_arc) if part
    ]
    payoffs = (kernel.get("reader_promise") or {}).get("core_payoffs") or []
    for item in payoffs:
        body = _kernel_text(item, "payoff") if isinstance(item, dict) else ""
        if body and body not in reader_promises:
            reader_promises.append(body)

    baseline_v0 = {
        "stage": "baseline_v0",
        "project_id": project_id,
        "title": project.get("title"),
        "genre": project.get("genre_primary"),
        "platform": project.get("platform_id"),
        "world_invariants": hard_invariants,
        "character_constraints": character_constraints,
        "reader_promises": reader_promises,
        "soft_preferences": soft_preferences,
        "total_rules": len(bible_rules),
    }
    return baseline_v0


async def compile_plan_v1(
    session: AsyncSession,
    project_id: str,
) -> dict[str, Any]:
    """阶段二编译：结合 Narrative Plan 与 Narrative Arcs，生成完整生效契约 Contract v1。"""
    baseline = await compile_baseline_v0(session, project_id)
    arcs = await narrative_arcs.list_arcs(session, project_id, status="active")

    # 结构节奏与冲突升级约束（Structural Constraints）
    structural_constraints: list[dict[str, Any]] = []
    for arc in arcs:
        structural_constraints.append(
            {
                "arc_id": str(arc["id"]),
                "arc_name": arc["name"],
                "layer": contract_service.STRUCTURAL,
                "core_promise": arc.get("core_promise"),
                "target_chapters": arc.get("target_chapters"),
                "milestones_count": len(arc.get("milestones") or []),
                "waive_allowed": True,  # 结构约束允许作者显式豁免
            }
        )

    contract_v1 = {
        "stage": "compiled_v1",
        "project_id": project_id,
        "baseline": baseline,
        "structural_constraints": structural_constraints,
        "active_arcs": [a["name"] for a in arcs],
        "compiled_at": "now",
    }
    return contract_v1
