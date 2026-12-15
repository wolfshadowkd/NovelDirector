"""Validation Engine：横向校验。

方案第十四部分要求校验覆盖 Kernel/Bible/Genesis/Canon/Planning/Contract/
Director/Delta/投射/伏笔十个维度，并且明确规定 `blocking` 必须阻止提交。

关键设计：**blocking 由代码算，模型只能出 warning/advisory。**
方案自己的 Prompt F 让模型输出 `severity: "blocking"`，同时又在权威规则里写
「不允许仅凭主观评分认定事实冲突」——两者不能同时成立。这里按后者实现：
- 确定性检查命中 → blocking；
- 模型输出的问题一律经 `authority.monotonic_severity` 压到 warning 以下；
- `commit_eligibility` 只读代码算出的 blocking 集合。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.model_config import model_config_manager
from app.db.session import fetch_all, fetch_one
from app.services.arch_v2 import authority
from app.services.arch_v2.authority import DELTA_DRAFT, monotonic_severity
from app.services.common import json_dumps
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.arch_v2.validation")

SYSTEM_PROMPT = """你是一名长篇小说一致性校验专家。

任务：对生成正文、Scene、Beat 和 Delta Draft 做分层校验。

校验维度：Canon、Bible、Contract、人物一致性、认知一致性、因果一致性、
规划一致性、Delta 一致性、伏笔一致性、叙事质量。

权威规则：
1. 已确认 Canon 不允许静默修改。
2. 人物错误认知不等于世界事实错误。
3. 未知内容不得被擅自补全。
4. 你只能提出 warning 与 advisory；blocking 由确定性检查决定，不由你决定。
5. 每个问题必须给出可定位证据。

输出 JSON：
{"checks":[{"check_type":"","status":"pass|fail","description":""}],
 "issues":[{"issue_type":"","severity":"warning|advisory","description":"",
            "evidence_refs":[""],"suggested_fixes":[""]}],
 "delta_consistency":{"status":"pass|fail","unmatched_deltas":[],"unsupported_facts":[]}}
输出只包含 JSON。"""

#: 确定性检查覆盖的维度。没有实现的维度不出现在结果里，而不是假装通过。
CHECK_TYPES = (
    "canon_consistency",
    "bible_consistency",
    "contract_compliance",
    "character_consistency",
    "knowledge_consistency",
    "causal_consistency",
    "plan_consistency",
    "delta_consistency",
    "foreshadow_consistency",
    "narrative_quality",
)

_ENTITY_TABLE = {
    "character": ("characters", "id"),
    "relationship": ("character_relationships", "id"),
    "item_holding": ("items", "id"),
    "knowledge": ("characters", "id"),
    "thread": ("plot_threads", "id"),
    "foreshadow": ("foreshadows", "id"),
    "truth_fragment": ("truth_fragments", "id"),
    "goal": ("goals", "id"),
    "character_goal": ("characters", "id"),
}


def _issue(
    *,
    issue_id: str,
    issue_type: str,
    severity: str,
    description: str,
    evidence: list[str] | None = None,
    fixes: list[str] | None = None,
    deterministic: bool = True,
) -> dict[str, Any]:
    return {
        "issue_id": issue_id,
        "issue_type": issue_type,
        "severity": severity,
        "description": description,
        "evidence_refs": evidence or [],
        "suggested_fixes": fixes or [],
        "resolution_status": "open",
        "deterministic": deterministic,
    }


async def _entity_exists(
    session: AsyncSession, project_id: str, domain: str, entity_id: str | None
) -> bool:
    if not entity_id:
        return False
    mapping = _ENTITY_TABLE.get(domain)
    if not mapping:
        return True  # 没有注册实体的域（world/timeline）不做归属检查
    table, column = mapping
    row = await fetch_one(
        session,
        f"SELECT 1 AS ok FROM {table} WHERE project_id = :pid AND {column} = :eid",
        pid=project_id,
        eid=entity_id,
    )
    return bool(row)


async def validate_delta_draft(
    session: AsyncSession,
    project_id: str,
    *,
    draft_id: str,
    chapter_id: str,
    expected_state_version: int,
    items: list[dict[str, Any]],
    chapter_text: str | None = None,
    draft_status: str = "draft",
) -> dict[str, Any]:
    """对一份 Delta 草案做确定性校验 + 模型建议，落 `validation_runs`。"""
    issues: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    blocking_ids: list[str] = []

    project = await fetch_one(
        session,
        "SELECT state_version, current_branch, current_loop FROM projects WHERE id = :pid",
        pid=project_id,
    )
    current_version = int((project or {}).get("state_version") or 0)

    # 1) 乐观锁：草案基于的状态版本已经过期 —— 必须重做，不能硬提交。
    if int(expected_state_version) != current_version:
        issue_id = "state_version_conflict"
        blocking_ids.append(issue_id)
        issues.append(
            _issue(
                issue_id=issue_id,
                issue_type="delta_consistency",
                severity="blocking",
                description=(
                    f"Delta 草案基于状态版本 {expected_state_version}，"
                    f"当前已是 {current_version}；请重新提取而不是覆盖。"
                ),
                fixes=["重新生成 Delta Draft", "或回滚到草案所基于的版本"],
            )
        )

    # 2) 章节是否已定稿（定稿后事实不可再改）
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no, status FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        issue_id = "chapter_not_found"
        blocking_ids.append(issue_id)
        issues.append(
            _issue(
                issue_id=issue_id,
                issue_type="delta_consistency",
                severity="blocking",
                description="Delta 指向的章节不属于本书。",
            )
        )
    elif chapter["status"] in {"finalized", "published"}:
        issue_id = "chapter_immutable"
        blocking_ids.append(issue_id)
        issues.append(
            _issue(
                issue_id=issue_id,
                issue_type="delta_consistency",
                severity="blocking",
                description="章节已定稿，事实不能静默修改；请走回滚或分支。",
            )
        )

    # 3) 逐条明细：实体归属、伏笔窗口、生死状态
    seen_seq: set[int] = set()
    for item in items:
        seq = int(item.get("seq") or 0)
        if seq in seen_seq:
            issue_id = f"dup_seq_{seq}"
            blocking_ids.append(issue_id)
            issues.append(
                _issue(
                    issue_id=issue_id,
                    issue_type="delta_consistency",
                    severity="blocking",
                    description=f"Delta 明细序号重复：{seq}",
                )
            )
        seen_seq.add(seq)

        domain = str(item.get("state_domain") or "")
        entity_id = item.get("subject_entity_id")
        if domain in _ENTITY_TABLE and not await _entity_exists(
            session, project_id, domain, str(entity_id) if entity_id else None
        ):
            issue_id = f"entity_missing_{seq}"
            blocking_ids.append(issue_id)
            issues.append(
                _issue(
                    issue_id=issue_id,
                    issue_type="canon_consistency",
                    severity="blocking",
                    description=f"第 {seq} 条明细引用的实体不属于本书或不存在。",
                    evidence=[str(entity_id)],
                )
            )

        if domain == "foreshadow" and str(item.get("operation")) == "reveal":
            row = await fetch_one(
                session,
                """
                SELECT id, state, reveal_window_start, reveal_window_end
                FROM foreshadows WHERE project_id = :pid AND id = :fid
                """,
                pid=project_id,
                fid=item.get("subject_entity_id"),
            )
            if row:
                chapter_no = int((chapter or {}).get("chapter_no") or 0)
                start = row.get("reveal_window_start")
                end = row.get("reveal_window_end")
                if start and chapter_no < int(start):
                    issue_id = f"foreshadow_too_early_{seq}"
                    blocking_ids.append(issue_id)
                    issues.append(
                        _issue(
                            issue_id=issue_id,
                            issue_type="foreshadow_consistency",
                            severity="blocking",
                            description=(
                                f"伏笔最早允许在第 {start} 章揭示，当前是第 {chapter_no} 章。"
                            ),
                            evidence=[str(row["id"])],
                        )
                    )
                if end and chapter_no > int(end):
                    issue_id = f"foreshadow_too_late_{seq}"
                    issues.append(
                        _issue(
                            issue_id=issue_id,
                            issue_type="foreshadow_consistency",
                            severity="warning",
                            description=(
                                f"伏笔的揭示窗口已过（第 {end} 章），本章揭示需要作者确认。"
                            ),
                            evidence=[str(row["id"])],
                        )
                    )

        if domain == "character" and str(item.get("state_path")) == "status":
            after = item.get("after_value")
            after_status = after.get("value") if isinstance(after, dict) else after
            if str(after_status) == "alive":
                row = await fetch_one(
                    session,
                    "SELECT status FROM characters WHERE project_id = :pid AND id = :cid",
                    pid=project_id,
                    cid=item.get("subject_entity_id"),
                )
                if row and row["status"] == "dead":
                    issue_id = f"resurrect_without_cause_{seq}"
                    blocking_ids.append(issue_id)
                    issues.append(
                        _issue(
                            issue_id=issue_id,
                            issue_type="canon_consistency",
                            severity="blocking",
                            description="人物已死亡，复活必须有明确因果（Correction 或分支）。",
                        )
                    )

    # 4) 模型建议：只进 warning/advisory，永远不进 blocking
    llm_issues = await _llm_review(
        session, project_id, chapter_text=chapter_text, items=items, chapter_id=chapter_id
    )
    for index, raw in enumerate(llm_issues):
        severity = monotonic_severity(raw.get("severity"), ceiling="warning")
        issues.append(
            _issue(
                issue_id=str(raw.get("issue_id") or f"llm_{index + 1}"),
                issue_type=str(raw.get("issue_type") or "narrative_quality"),
                severity=severity,
                description=str(raw.get("description") or "").strip() or "语义校验建议",
                evidence=[str(v) for v in (raw.get("evidence_refs") or [])],
                fixes=[str(v) for v in (raw.get("suggested_fixes") or [])],
                deterministic=False,
            )
        )

    failed_types = {issue["issue_type"] for issue in issues}
    for check_type in CHECK_TYPES:
        if check_type in failed_types:
            blocked = any(
                issue["issue_type"] == check_type and issue["severity"] == "blocking"
                for issue in issues
            )
            checks.append(
                {
                    "check_type": check_type,
                    "status": "fail",
                    "severity": "blocking" if blocked else "warning",
                    "description": "发现待处理问题",
                }
            )
        elif check_type in {"delta_consistency", "canon_consistency", "foreshadow_consistency"}:
            checks.append(
                {
                    "check_type": check_type,
                    "status": "pass",
                    "severity": "blocking",
                    "description": "确定性检查通过",
                }
            )

    overall = "blocked" if blocking_ids else ("warning" if issues else "pass")
    row = await fetch_one(
        session,
        """
        INSERT INTO validation_runs
            (project_id, target_object_type, target_object_id, target_version,
             overall_status, checks, issues, delta_consistency,
             blocking_issue_ids, engine)
        VALUES
            (:pid, :ttype, :tid, :tver, :status,
             CAST(:checks AS JSONB), CAST(:issues AS JSONB), CAST(:delta AS JSONB),
             CAST(:blocking AS JSONB), 'deterministic+llm')
        RETURNING *
        """,
        pid=project_id,
        ttype=DELTA_DRAFT,
        tid=draft_id,
        tver=1,
        status=overall,
        checks=json_dumps(checks),
        issues=json_dumps(issues),
        delta=json_dumps({"status": "fail" if blocking_ids else "pass"}),
        blocking=json_dumps(blocking_ids),
    )
    return {
        "id": str(row["id"]),
        "overall_status": overall,
        "checks": checks,
        "issues": issues,
        "blocking_issue_ids": blocking_ids,
        "commit_eligible": not blocking_ids,
    }


async def _llm_review(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_text: str | None,
    items: list[dict[str, Any]],
    chapter_id: str,
) -> list[dict[str, Any]]:
    """模型语义复核。失败即跳过：校验引擎不能因为模型挂了就判整章不通过。"""
    from app.services.arch_v2 import context as context_service

    canon = await context_service.load_recent_canon(
        session, project_id, chapter_no=10_000, limit=20
    )
    payload = {
        "chapter_text": (chapter_text or "")[:12000],
        "delta_items": items,
        "canon_events": canon,
    }
    try:
        response = await model_gateway.chat_completion(
            node="validation",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": "请校验以下内容：\n" + json_dumps(payload),
                },
            ],
            session=session,
            prompt_template="architecture_validation",
            prompt_version="v1",
            temperature=0.1,
            max_tokens=16384,
            response_format={"type": "json_object"},
            # 语义复核只是非阻断建议：模型失败就明说"没看"，不拿空结果冒充"没发现问题"。
            fallback_fn=(
                (lambda: {"checks": [], "issues": []})
                if model_config_manager.get_config().provider == "fake"
                else None
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 语义复核失败不得阻断提交
        logger.warning("语义复核失败（未产生建议，不阻断提交）：%s", exc)
        return []
    parsed = response.parsed_json or {}
    issues = parsed.get("issues") if isinstance(parsed, dict) else None
    return [item for item in (issues or []) if isinstance(item, dict)]


async def get_validation(session: AsyncSession, project_id: str, run_id: str) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT * FROM validation_runs WHERE project_id = :pid AND id = :rid",
        pid=project_id,
        rid=run_id,
    )
    if not row:
        from app.core.errors import NotFound

        raise NotFound("validation run not found", details={"validation_id": run_id})
    return {
        "id": str(row["id"]),
        "target_object_type": row["target_object_type"],
        "target_object_id": str(row["target_object_id"] or ""),
        "overall_status": row["overall_status"],
        "checks": row["checks"],
        "issues": row["issues"],
        "blocking_issue_ids": row["blocking_issue_ids"],
        "commit_eligible": not (row["blocking_issue_ids"] or []),
        "created_at": row["created_at"],
    }


async def recent(session: AsyncSession, project_id: str, limit: int = 20) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id, target_object_type, target_object_id, overall_status,
               blocking_issue_ids, created_at
        FROM validation_runs
        WHERE project_id = :pid
        ORDER BY created_at DESC LIMIT :limit
        """,
        pid=project_id,
        limit=limit,
    )


def conflict_notes() -> dict[str, Any]:
    return {
        "matrix": authority.CONFLICT_MATRIX,
        "severity_ceiling_for_model": "warning",
    }
