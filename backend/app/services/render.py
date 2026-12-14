from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import uuid as uuid_module
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import Conflict, HardValidationFailed, NotFound
from app.core.model_config import model_config_manager
from app.db.session import fetch_all, fetch_one
from app.services import contract as contract_service
from app.services import fake_llm, length
from app.services import runtime as runtime_service
from app.services.analytics import record_event
from app.services.common import (
    checksum,
    count_words,
    json_dumps,
    touch_project,
    transaction,
)
from app.services.facts import check_facts, covers
from app.services.model_gateway import model_gateway
from app.services.state.presentation import transition_spec, write_spec_body
from app.services.state.state_view import load_state

logger = logging.getLogger("noveldirector.render")

REVIEW_DIMENSIONS = (
    "hook",
    "emotion_fit",
    "pacing",
    "payoff_density",
    "ooc",
    "water",
    "pov",
)


class ReviewDimensions(BaseModel):
    model_config = ConfigDict(extra="allow")

    hook: float
    emotion_fit: float
    pacing: float
    payoff_density: float
    ooc: float
    water: float
    pov: float


class ReviewScores(BaseModel):
    """Contract for the Reviewer node's JSON output.

    Before this existed, a missing key crashed the request with KeyError/500 and
    a stringly-typed total_score crashed float(). Validation makes malformed
    model output a *degraded* review instead of an outage.
    """

    model_config = ConfigDict(extra="allow")

    dimensions: ReviewDimensions
    total_score: float
    hard_checks: dict[str, Any] = {}
    text_checks: dict[str, Any] = {}


#: Reviewer 节点的输出契约。**必须**随提示词一起交给模型。
#:
#: 这里原来只在内联提示词里列了七个维度名（"对 hook/emotion_fit/... 进行评分并给出
#: 结构化 JSON"），既没给 key 结构也没说量纲。模型于是自己猜出一套形状：
#: `{"chapter_review": {"scores": {"hook": {"score": 8, "verdict": ..., "evidence": [...]}}}}`
#: ——分数不是数字而是对象、没有 `total_score`、外面还多包一层。`ReviewScores`
#: 校验失败，整份真实评审被丢弃，再由 `fake_llm.review_scores` 的 70~100 假分顶替，
#: 并因 `model_degraded` 把闸门判死（2026-12-13 第 1 章，日志 `reviewer returned
#: malformed scores`）。契约只写在模型看得见的地方，才不会再出现两套定义。
REVIEWER_JSON_CONTRACT = """{
  "chapter_review": {
    "word_count": "integer（本章正文字数）",
    "scores": {
      "hook": "number（0~100，整数或一位小数）",
      "emotion_fit": "number（0~100）",
      "pacing": "number（0~100）",
      "payoff_density": "number（0~100）",
      "ooc": "number（0~100）",
      "water": "number（0~100）",
      "pov": "number（0~100）"
    },
    "total_score": "number（0~100，七个维度的加权或算术平均）",
    "key_issues": ["string（必须修的问题，按严重度排序）"],
    "revision_priority": ["string（P0/P1/P2 开头的修改指令）"],
    "overall": {"grade": "string（A/B/C/D）", "summary": "string（一到两句结论）"}
  }
}"""


def _coerce_review_scores(parsed: Any) -> ReviewScores | None:
    """把模型返回的审稿 JSON 收敛成 `ReviewScores`；收敛不了返回 None。

    ## 为什么不是直接 `ReviewScores.model_validate`

    模型猜形状是常态，而且猜法**部分是对的**：七个维度名和后端 `ReviewDimensions`
    一一对应，只是值多包了一层 `{"score": 8, "verdict": ..., "evidence": [...]}`，
    外面还多套了一个 `chapter_review`，并且没给 `total_score`。严格校验会把这份
    质量很高的评审整份丢掉——丢掉之后拿假分数顶替，等于用「JSON 键名没对上」
    否掉一个真实的 6 分制判决。

    ## 收敛规则（每一条都必须能说清在替模型做什么）

    1. **剥外层包装**：`chapter_review` / `review` / `result` 里包着实参时取出来。
    2. **只认已知维度**，值可以是 `number`、`"8"`、`{"score": 8}`、`{"score": "8/10"}`。
    3. **量纲统一到百分制**：已知维度全部 <= 10 且至少有一个的时候，按 10 分制
       ×10 换算；否则视为已是百分制。这条判据写在这里而不是提示词里，是因为
       模型自报的量纲不可信，而**七维全 <= 10 不可能是刻意打的百分制低分**
       （那意味着七项全部不及格，模型会明说）。
    4. **总分为均值**：给了 `total_score` 且是合法数字就用；给了但不是数字（包括
       `{"score": 88}`）就取 `.score`；都没有就按七维均值算。**只做聚合，不编造**——
       均值是这七个数本身的结果，不是凭空造的新分数。
    5. 缺任何一个维度都返回 None：少一维的均值不是这一章的分数。
    """
    if not isinstance(parsed, dict):
        return None

    # 1. 剥外层包装
    for wrapper in ("chapter_review", "review", "result"):
        inner = parsed.get(wrapper)
        if isinstance(inner, dict):
            parsed = inner
            break

    raw_scores = parsed.get("scores")
    if not isinstance(raw_scores, dict):
        # 已经是后端自己的形状（`dimensions` + `total_score`）：契约本就是它，
        # 不必绕一圈收敛，直接交回 pydantic 校验。
        if isinstance(parsed.get("dimensions"), dict):
            try:
                return ReviewScores.model_validate(parsed)
            except Exception:  # noqa: BLE001 - 校验不过就按「解不了」处理
                return None
        return None

    def _to_number(value: Any) -> float | None:
        """`8` / `"8"` / `"8/10"` / `{"score": 8}` → float；其它一律 None。"""
        if isinstance(value, dict):
            value = value.get("score")
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            head = value.strip().split("/")[0].strip()
            try:
                return float(head)
            except ValueError:
                return None
        return None

    dims: dict[str, float] = {}
    for name in REVIEW_DIMENSIONS:
        # 缺任一维度就放弃：少一维的均值不是这一章的分数。
        if name not in raw_scores:
            return None
        number = _to_number(raw_scores[name])
        if number is None:
            return None
        dims[name] = number

    # 3. 量纲统一：七维全不超过 10 → 视为 10 分制
    is_ten_scale = bool(dims) and all(v <= 10.0 for v in dims.values())
    if is_ten_scale:
        dims = {k: v * 10 for k, v in dims.items()}

    mean = sum(dims.values()) / len(dims) if dims else 0.0
    # 4. 总分：取模型给的，没有就按七维均值；与均值差太远则不信自报值。
    total = _to_number(parsed.get("total_score"))
    if total is not None and is_ten_scale:
        # dims 已换算成百分制，total 若仍是 10 分制也要跟着换算
        total *= 10
    if total is None or abs(total - mean) > 50:
        # 自报总分与七维均值差得太远，说明量纲仍不一致（例如 dims 是 10 分制
        # 而 total 写了 88）。以七维均值为准：它是能逐个核对的。
        total = mean

    hard: dict[str, Any] = {}
    overall = parsed.get("overall")
    if isinstance(overall, dict):
        grade = str(overall.get("grade") or "").strip()
        if grade:
            hard["review_grade"] = grade
        summary = str(overall.get("summary") or "").strip()
        if summary:
            hard["review_summary"] = summary
    return ReviewScores(
        dimensions={k: round(v, 1) for k, v in dims.items()},
        total_score=round(total, 1),
        hard_checks=hard,
        text_checks={
            "key_issues": [str(x) for x in (parsed.get("key_issues") or [])],
            "revision_priority": [str(x) for x in (parsed.get("revision_priority") or [])],
        },
    )


def _review_scores_from_cache(cached: Any) -> ReviewScores | None:
    """把执行缓存里的审稿结果转成 `ReviewScores`；不是 V2 形态就返回 None。

    ## 为什么需要这道转换

    `_EXECUTION_STATE_CACHE` 是**跨引擎共享**的。V3 回合引擎放进去的是
    `ChapterReviewOutputV3`：它的 `scores` 可以为 `None`，而且压根没有
    `contract_violations` / `actionable_fix_instructions` 这两个字段。

    这里原来按 V2 结构硬读：

        dims = rev_v2.scores.model_dump()          # scores 为 None → AttributeError
        len(rev_v2.contract_violations) == 0       # 字段不存在 → AttributeError

    这个函数在渲染链路里，一崩就是整章渲染 500，而错误信息里只有
    「'NoneType' object has no attribute 'model_dump'」，根本看不出是引擎串味。

    ## 为什么不给 V3 编一个分数

    返回 None 时调用方会照常跑一次审稿模型，多花一次调用。这是刻意的：
    `total_score` 直接决定这一章能不能过闸（`passed = hard_passed and
    total_score >= review_pass_score`，默认 70）。编一个分数等于伪造放行或
    拦截的依据——宁可多花一次调用，也不让一个假数字决定正文能不能发。
    """
    if cached is None:
        return None

    scores = getattr(cached, "scores", None)
    violations = getattr(cached, "contract_violations", None)
    fixes = getattr(cached, "actionable_fix_instructions", None)
    if scores is None or violations is None or fixes is None:
        return None

    dims = scores.model_dump()
    # 将 v2 的 10 分制标准统一换算成百分制
    converted_dims = {
        "hook": float(dims.get("hook_and_cliffhanger", 8) * 10),
        "emotion_fit": float(dims.get("tone_and_emotion_fit", 8) * 10),
        "pacing": float(dims.get("pacing_and_anti_water", 8) * 10),
        "payoff_density": float(dims.get("payoff_and_tension", 8) * 10),
        "ooc": float(dims.get("character_voice_and_ooc", 8) * 10),
        "water": float(dims.get("pacing_and_anti_water", 8) * 10),
        "pov": float(dims.get("pov_consistency", 8) * 10),
    }
    total = sum(converted_dims.values()) / len(converted_dims)
    return ReviewScores(
        dimensions=converted_dims,
        total_score=round(total, 1),
        hard_checks={"no_contract_violations": len(violations) == 0},
        text_checks={
            "actionable_fix_instructions": fixes,
            "contract_violations": violations,
        },
    )



def _key(prefix: str, value: str | None, *, fallback: str | None = None) -> str:
    """Build an idempotency key.

    A missing key used to fall back to a random UUID, so every retry became a
    brand-new job: duplicate renders, duplicate chapter versions and duplicate
    model spend. Callers must now either pass the client key or a deterministic
    fallback derived from the logical inputs.
    """
    raw = value or fallback
    if not raw:
        raise HardValidationFailed(
            "missing idempotency key and no deterministic fallback",
            details={"prefix": prefix},
        )
    candidate = f"{prefix}:{raw}"
    if len(candidate) <= 80:
        return candidate
    return f"{prefix}:{hashlib.sha256(candidate.encode()).hexdigest()[:48]}"


def _deterministic_key(prefix: str, *parts: Any) -> str:
    material = "|".join("" if part is None else str(part) for part in parts)
    return _key(prefix, hashlib.sha256(material.encode("utf-8")).hexdigest()[:48])


async def _chapter(session: AsyncSession, project_id: str, chapter_id: str) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT * FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not row:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    return row


async def update_chapter_settings(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    length_preset: str,
) -> dict[str, Any]:
    """调整章节篇幅档位（FR-ONB-08）。

    档位只决定目标字数与每拍预算，不改已写正文：字数硬校验按「目标 ±10%」判定，
    所以改档后若现有版本已落在新目标的可接受区间之外，返回 `needs_rerender=True`
    提示重渲染，而不是悄悄把旧正文判成不合格。定稿/发布后的章节不允许再改。
    """
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "chapter is already finalized; length preset can no longer change",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        project = await fetch_one(
            session,
            "SELECT p.chapter_word_target, pp.chapter_word_min, pp.chapter_word_max "
            "FROM projects p LEFT JOIN platform_profiles pp ON pp.id = p.platform_id "
            "WHERE p.id = :pid",
            pid=project_id,
        )
        plan = length.beat_plan(
            (project or {}).get("chapter_word_min"),
            (project or {}).get("chapter_word_max"),
            length_preset,
            preferred_target=(project or {}).get("chapter_word_target"),
        )
        updated = await fetch_one(
            session,
            "UPDATE chapters SET length_preset = :preset, updated_at = now() "
            "WHERE project_id = :pid AND id = :cid RETURNING *",
            pid=project_id,
            cid=chapter_id,
            preset=plan["preset"],
        )
        version = await fetch_one(
            session,
            "SELECT word_count FROM chapter_versions "
            "WHERE project_id = :pid AND chapter_id = :cid AND is_current",
            pid=project_id,
            cid=chapter_id,
        )
        words = int((version or {}).get("word_count") or 0)
        return {
            "chapter": updated,
            "length_plan": plan,
            "current_word_count": words if version else None,
            # 和 C10 同一口径（目标 ±10%）：2707 字的 2500 字章节不需要重渲染。
            "needs_rerender": bool(version)
            and not (plan["accept_min"] <= words <= plan["accept_max"]),
        }


def _format_character_fingerprints(state: dict[str, Any], actors: list[Any] | None = None) -> str:
    """Extract and format character dialogue styles and traits per FR-REN-01."""
    chars = state.get("characters", [])
    if not chars:
        return ""
    relevant = []
    actor_ids = {str(a) for a in (actors or [])}
    for c in chars:
        if actor_ids and str(c.get("id")) in actor_ids or not actor_ids and c.get("role") in {"protagonist", "deuteragonist", "antagonist"}:
            relevant.append(c)
    if not relevant:
        relevant = chars[:3]
    lines = []
    for c in relevant:
        name = c.get("name") or "未知角色"
        role = c.get("role") or "配角"
        style = c.get("speech_style") or c.get("dialogue_style") or "符合商业网文主流口吻"
        traits = ", ".join(c.get("traits", [])) if isinstance(c.get("traits"), list) else str(c.get("traits") or "")
        lines.append(f"- 【{name}】({role})：语言风格要求：{style}；人设特征：{traits or '果决'}")
    return "\n".join(lines)


async def render_gate_report(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    persist: bool = False,
) -> dict[str, Any]:
    """渲染闸门的**只读判定**，返回结构化缺项而不是直接抛错。

    评审 D3：旧闸门只判 `status == 'directing'` 与「每条 must_enact 恰一个主
    呈现」，既不判完成度也不给缺项清单，前端只能「点了才 409」。现在把判定
    拆出来，UI 在按钮上直接列还差什么。

    `persist` 只有**真正跨越闸门**（`_prepare_render` 里那次）才为 True。
    同一段判定还挂在 `GET /render-gate` 上给前端轮询用，读接口写审计制品等于
    每刷新一次页面就多一条「当时的判定」——制品立刻失去「一次决策一份证据」
    的含义，而且把 GET 变成了写操作。
    """
    chapter = await fetch_one(
        session,
        """
        SELECT c.status, c.goal_id, c.goal_reached_at,
               g.structural_completion, g.completion_detail
        FROM chapters c LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})

    detail = chapter.get("completion_detail") or {}
    manual = detail.get("manual_conclude") if isinstance(detail, dict) else None

    active_session = await fetch_one(
        session,
        "SELECT id FROM director_sessions WHERE project_id = :pid AND chapter_id = :cid "
        "AND status = 'active'",
        pid=project_id,
        cid=chapter_id,
    )
    # 只要章节已显式收束（manual_conclude）或状态不再是 directing，遗留的未关闭会话均为历史孤儿会话，
    # 闸门判定时自动收敛归档，绝不阻断后续正文渲染。
    if active_session and (
        manual
        or chapter.get("status") in {"goal_reached", "ready_to_render", "rendered", "reviewing"}
    ):
        await session.execute(
            text(
                "UPDATE director_sessions SET status = 'closed', closed_at = now() "
                "WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        active_session = None
    coverage = float(detail.get("must_happen_coverage") or 0.0) if isinstance(detail, dict) else 0.0
    completion = float(chapter.get("structural_completion") or 0.0)
    hook_planned = bool(detail.get("hook_planned")) if isinstance(detail, dict) else False
    must_rows = (detail.get("must_happen") or []) if isinstance(detail, dict) else []
    covered = sum(1 for row in must_rows if row.get("covered"))
    total_must = len(must_rows)

    rows = await fetch_all(
        session,
        """
        SELECT i.id, i.entity_type, i.field,
               count(bdi.id) FILTER (WHERE bdi.is_primary AND bdi.mode = 'enact') AS primaries
        FROM delta_items i
        JOIN state_deltas d ON d.id = i.delta_id
        LEFT JOIN beat_delta_items bdi ON bdi.delta_item_id = i.id
        WHERE d.project_id = :pid AND d.chapter_id = :cid
          AND d.status = 'committed'
          AND d.branch_no = (SELECT current_branch FROM projects WHERE id = :pid)
          AND i.must_present
        GROUP BY i.id, i.entity_type, i.field
        """,
        pid=project_id,
        cid=chapter_id,
    )
    problems = [
        {
            "delta_item_id": str(r["id"]),
            "entity_type": r["entity_type"],
            "field": r["field"],
            "primaries": int(r["primaries"] or 0),
        }
        for r in rows
        if int(r["primaries"] or 0) != 1
    ]

    # G4-A：确定性预检（契约四档强度 + 豁免）。这里只拦事实，不评质量；
    # 质量归 G5，语义预检归 G4-B。
    gate = await contract_service.evaluate_gate(
        session, project_id, chapter_id, gate="G4-A", persist=persist
    )

    missing: list[str] = []
    if active_session:
        missing.append("session_active")
    for violation in gate["hard_failures"] + gate["structural_failures"]:
        rule_key = str(violation.get("rule_key"))
        if rule_key == "structural.completion":
            threshold = _rule_threshold(gate, "structural.completion", 0.9)
            missing.append(f"structural_completion:{completion:.2f}/{threshold:.2f}")
        elif rule_key == "goal.must_happen_coverage":
            missing.append(f"must_happen:{covered}/{total_must}")
        elif rule_key == "hook.planned":
            missing.append("hook_spec")
        elif rule_key == "spec.coverage":
            missing.append(f"spec_assignment:{len(problems)}")
        else:
            missing.append(rule_key)
    # 去重但保序：同一规则只报一次，避免前端把同一个缺项列三遍。
    missing = list(dict.fromkeys(missing))

    return {
        "chapter_id": chapter_id,
        "ready": not missing,
        "missing": missing,
        "completion": completion,
        "must_happen": {"covered": covered, "total": total_must, "coverage": coverage},
        "hook_planned": hook_planned,
        "manual_conclude": manual,
        "chapter_status": chapter.get("status"),
        "goal_reached_at": chapter.get("goal_reached_at"),
        "active_session_id": str(active_session["id"]) if active_session else None,
        "problems": problems,
        "g4a": gate,
        "contract": {
            "version": gate["contract_version"],
            "confirmed": gate["contract_confirmed"],
        },
    }


def _rule_threshold(gate: dict[str, Any], rule_key: str, default: float) -> float:
    for violation in gate.get("violations") or []:
        if violation.get("rule_key") == rule_key:
            text_value = str(violation.get("reason") or "")
            if "/" in text_value:
                try:
                    return float(text_value.split("/")[-1].strip())
                except ValueError:
                    return default
    return default


async def list_script_cards(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any]:
    """FR-DIR-12：场景脚本卡。每场一卡，列 Beat 与其主呈现的状态变化。

    评审 P1-8：后端此前**没有** beats/specs 的读接口，右栏只能列 Delta 摘要
    还标成 `Beat #N`。Delta 不是 Beat，一条 Delta 可以派生多个 Beat。
    """
    chapter = await _chapter(session, project_id, chapter_id)
    scenes = await fetch_all(
        session,
        "SELECT id, seq, location_name, goal_text, conflict, summary, outcome, pov_character "
        "FROM scenes WHERE project_id = :pid AND chapter_id = :cid ORDER BY seq",
        pid=project_id,
        cid=chapter_id,
    )
    beats = await fetch_all(
        session,
        "SELECT id, scene_id, seq, beat_type, delta_summary FROM beats "
        "WHERE project_id = :pid AND chapter_id = :cid ORDER BY seq",
        pid=project_id,
        cid=chapter_id,
    )
    specs = await fetch_all(
        session,
        "SELECT beat_id, id, spec_version, spec FROM beat_render_specs "
        "WHERE project_id = :pid AND chapter_id = :cid AND is_current",
        pid=project_id,
        cid=chapter_id,
    )
    spec_by_beat = {str(row["beat_id"]): row for row in specs}

    cards: dict[str, list[dict[str, Any]]] = {}
    for beat in beats:
        spec = spec_by_beat.get(str(beat["id"])) or {}
        body = spec.get("spec") or {}
        cards.setdefault(str(beat["scene_id"]), []).append(
            {
                "beat_id": str(beat["id"]),
                "seq": int(beat["seq"]),
                "beat_type": beat["beat_type"],
                "delta_summary": beat["delta_summary"],
                "spec_id": str(spec["id"]) if spec else None,
                "spec_version": int(spec["spec_version"]) if spec else None,
                "facts": body.get("facts_to_present") or [],
                "presentation_order": body.get("presentation_order") or [],
                "must_not_include": body.get("must_not_include") or [],
                "focus": body.get("focus"),
            }
        )

    return {
        "chapter_id": chapter_id,
        "chapter_status": chapter["status"],
        "scenes": [
            {
                "id": str(scene["id"]),
                "seq": int(scene["seq"]),
                "location_name": scene["location_name"],
                "goal_text": scene["goal_text"],
                "conflict": scene["conflict"],
                "summary": scene["summary"],
                "outcome": scene["outcome"],
                "pov_character": str(scene["pov_character"]) if scene["pov_character"] else None,
                "beats": cards.get(str(scene["id"]), []),
            }
            for scene in scenes
        ],
    }


async def patch_beat_spec(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    beat_id: str,
    payload: Any,
) -> dict[str, Any]:
    """只许改呈现顺序与禁写项；动事实就 422（PRD 15.6 / FR-DIR-12）。"""
    async with transaction(session):
        beat = await fetch_one(
            session,
            "SELECT id, chapter_id FROM beats WHERE project_id = :pid AND id = :bid",
            pid=project_id,
            bid=beat_id,
        )
        if not beat:
            raise NotFound("beat not found", details={"beat_id": beat_id})
        if str(beat["chapter_id"]) != str(chapter_id):
            raise HardValidationFailed(
                "beat does not belong to this chapter",
                details={"beat_id": beat_id, "chapter_id": chapter_id},
            )
        current = await fetch_one(
            session,
            "SELECT id, spec FROM beat_render_specs WHERE project_id = :pid "
            "AND beat_id = :bid AND is_current",
            pid=project_id,
            bid=beat_id,
        )
        if not current:
            raise HardValidationFailed(
                "beat has no current render spec yet", details={"beat_id": beat_id}
            )
        body = dict(current.get("spec") or {})
        fact_ids = [
            str(fact.get("delta_item_id"))
            for fact in (body.get("facts_to_present") or [])
            if fact.get("delta_item_id")
        ]
        order = getattr(payload, "presentation_order", None)
        must_not = getattr(payload, "must_not_include", None)
        if order is not None:
            requested = [str(item) for item in order]
            unknown = [item for item in requested if item not in fact_ids]
            if unknown:
                raise HardValidationFailed(
                    "呈现顺序只能重排本拍已有的事实，不能新增或改写事实",
                    details={"unknown_delta_item_ids": unknown, "allowed": fact_ids},
                )
            missing = [item for item in fact_ids if item not in requested]
            if missing:
                raise HardValidationFailed(
                    "呈现顺序必须包含本拍全部事实",
                    details={"missing_delta_item_ids": missing},
                )
            body["presentation_order"] = requested
        if must_not is not None:
            body["must_not_include"] = [
                str(text_value).strip() for text_value in must_not if str(text_value).strip()
            ][:20]
        row = await write_spec_body(session, project_id, chapter_id, beat_id, body)
    return {
        "beat_id": beat_id,
        "spec_id": str(row["id"]),
        "spec_version": int(row["spec_version"]),
        "spec": row["spec"],
    }


async def _render_gate(session: AsyncSession, project_id: str, chapter_id: str) -> None:
    # 这里是真的要过闸门（渲染马上开始），判定结果必须留制品。
    report = await render_gate_report(session, project_id, chapter_id, persist=True)
    if report["ready"]:
        return
    if "session_active" in report["missing"]:
        raise Conflict(
            "本章导演推进会话仍在进行中（未收束）。请在导演台完成推进并收束会话后，方可进入渲染。",
            details={"chapter_id": chapter_id, "gate": report},
        )
    if report["chapter_status"] == "directing":
        raise HardValidationFailed(
            "本章大纲目标推进尚未达标（status = directing）。必须在导演台完成多轮推进收束会话（达成 goal_reached）后方可渲染。",
            details={"chapter_status": report["chapter_status"], "gate": report},
        )
    raise HardValidationFailed(
        "本章尚未满足渲染条件：" + "、".join(report["missing"]),
        details={"gate": report, "missing": report["missing"]},
    )


async def _replay_render_job(
    session: AsyncSession, project_id: str, key: str
) -> dict[str, Any] | None:
    """Return the finished render for this idempotency key, if any."""
    job = await fetch_one(
        session,
        "SELECT * FROM render_jobs WHERE project_id = :pid AND idempotency_key = :key",
        pid=project_id,
        key=key,
    )
    if not job or job["status"] != "succeeded":
        return None
    version_id = (job.get("payload") or {}).get("chapter_version_id")
    if not version_id:
        return None
    version = await fetch_one(
        session,
        "SELECT * FROM chapter_versions WHERE project_id = :pid AND id = :vid",
        pid=project_id,
        vid=version_id,
    )
    if not version:
        return None
    return {"chapter_version": version, "render_job": job, "replay": True}


async def _mark_render_job_failed(
    session: AsyncSession, project_id: str, job_id: str, reason: str
) -> None:
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        await session.execute(
            text(
                """
                UPDATE render_jobs
                SET status = 'failed', finished_at = now(), updated_at = now(),
                    payload = payload || CAST(:payload AS JSONB)
                WHERE id = :jid AND status <> 'succeeded'
                """
            ),
            {
                "jid": job_id,
                "payload": json_dumps({"error": reason}),
            },
        )


async def _prepare_render(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    idempotency_key: str | None,
) -> dict[str, Any]:
    """Phase 1: validate the gate and reserve a `render_jobs` row.

    Returns either ``{"replay": <finished render>}`` or the render context
    (job row, beats, project, specs, state). Everything in the context is a
    plain dict, so it can be handed to a background task that owns a different
    session.
    """
    key = _key("render", idempotency_key) if idempotency_key else None

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        if key is not None:
            replay = await _replay_render_job(session, project_id, key)
            if replay:
                return {"replay": replay, "key": key}

        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "chapter is finalized; roll back before re-rendering",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        if chapter["status"] == "invalidated":
            raise Conflict(
                "chapter was invalidated by rollback; commit a new Delta before rendering",
                details={"chapter_id": chapter_id},
            )
        await _render_gate(session, project_id, chapter_id)

        beats = await fetch_all(
            session,
            """
            SELECT b.*, s.location_name, s.goal_text, s.conflict, s.summary AS scene_summary
            FROM beats b JOIN scenes s ON s.id = b.scene_id
            WHERE b.project_id = :pid AND b.chapter_id = :cid
            ORDER BY s.seq, b.seq
            """,
            pid=project_id,
            cid=chapter_id,
        )
        if not beats:
            raise HardValidationFailed(
                "chapter has no Beats to render", details={"chapter_id": chapter_id}
            )

        project = await fetch_one(
            session,
            "SELECT p.id, p.state_version, p.current_branch, p.current_plan_version_id, "
            "       pp.chapter_word_min, pp.chapter_word_max "
            "FROM projects p LEFT JOIN platform_profiles pp ON pp.id = p.platform_id "
            "WHERE p.id = :pid",
            pid=project_id,
        )
        beat_length = length.beat_plan(
            project.get("chapter_word_min"),
            project.get("chapter_word_max"),
            chapter.get("length_preset"),
        )
        spec_rows = await fetch_all(
            session,
            "SELECT s.* FROM beat_render_specs s "
            "WHERE s.project_id = :pid AND s.chapter_id = :cid AND s.is_current",
            pid=project_id,
            cid=chapter_id,
        )
        specs_by_beat = {str(row["beat_id"]): row for row in spec_rows}
        state = await load_state(session, project_id)

        if key is None:
            # Deterministic fallback: same state version + same plan + same
            # current specs means the same logical render, so a client retry
            # (or a double click) must replay instead of rendering twice.
            fingerprint = ",".join(
                f"{row['beat_id']}:{row['spec_version']}"
                for row in sorted(spec_rows, key=lambda item: str(item["beat_id"]))
            )
            key = _deterministic_key(
                "render",
                project_id,
                chapter_id,
                int(project["state_version"]),
                project.get("current_plan_version_id"),
                fingerprint,
            )
            replay = await _replay_render_job(session, project_id, key)
            if replay:
                return {"replay": replay, "key": key}

        base_payload = json_dumps({"beats_total": len(beats), "beats_done": 0})
        job = await fetch_one(
            session,
            "SELECT * FROM render_jobs WHERE project_id = :pid AND idempotency_key = :key",
            pid=project_id,
            key=key,
        )
        if job and job["status"] == "succeeded":
            # The version row may have been deleted by a rollback even though
            # the job still says succeeded; fall through and render again.
            replay = await _replay_render_job(session, project_id, key)
            if replay:
                return {"replay": replay, "key": key}
        if job and job["status"] in {"queued", "running"}:
            # 进程内 task 会因为 reload / 崩溃消失，而 DB 行还停在 running。
            # 先判定是不是孤儿任务：是就回收并继续，不是才 409。
            # `commit=False`：这里在 transaction() 内，由外层事务落盘。
            if not await _reap_stale_job(session, job, commit=False):
                # Never start a second render for the same logical request: it
                # would double the model spend and race the version counter.
                raise Conflict(
                    "this render is already in progress",
                    details={
                        "chapter_id": chapter_id,
                        "render_job_id": str(job["id"]),
                        "status": job["status"],
                    },
                )
            job = await fetch_one(
                session,
                "SELECT * FROM render_jobs WHERE id = :jid",
                jid=str(job["id"]),
            )
        # A different key does not make it a different render: the partial
        # unique index only allows one active chapter job, so inserting a new
        # row would raise IntegrityError (a 500) instead of a clear 409.
        active = await fetch_one(
            session,
            """
            SELECT id, status FROM render_jobs
            WHERE project_id = :pid AND chapter_id = :cid
              AND beat_id IS NULL AND status IN ('queued', 'running')
              AND idempotency_key <> :key
            LIMIT 1
            """,
            pid=project_id,
            cid=chapter_id,
            key=key,
        )
        if active and not await _reap_stale_job(session, active, commit=False):
            raise Conflict(
                "a render is already in progress for this chapter",
                details={
                    "chapter_id": chapter_id,
                    "render_job_id": str(active["id"]),
                    "status": active["status"],
                },
            )
        if job:
            # A failed attempt reuses its row so the client's key still works
            # and the retry stays traceable as the same logical job.
            job = await fetch_one(
                session,
                """
                UPDATE render_jobs
                SET status = 'queued', attempt = attempt + 1,
                    payload = CAST(:payload AS JSONB), last_error = NULL,
                    locked_at = NULL, locked_by = NULL, finished_at = NULL,
                    updated_at = now()
                WHERE id = :jid
                RETURNING *
                """,
                jid=job["id"],
                payload=base_payload,
            )
        else:
            job = await fetch_one(
                session,
                """
                INSERT INTO render_jobs
                    (project_id, chapter_id, job_type, status, attempt,
                     idempotency_key, payload)
                VALUES (:pid, :cid, 'render_chapter', 'queued', 1, :key,
                        CAST(:payload AS JSONB))
                RETURNING *
                """,
                pid=project_id,
                cid=chapter_id,
                key=key,
                payload=base_payload,
            )

    return {
        "key": key,
        "job": job,
        "beats": beats,
        "project": project,
        "specs_by_beat": specs_by_beat,
        "state": state,
        "beat_length": beat_length,
    }


async def _execute_render(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Phase 2 + 3: generate Beat prose, then persist the chapter atomically."""
    job = ctx["job"]
    beats = ctx["beats"]
    project = ctx["project"]
    specs_by_beat = ctx["specs_by_beat"]
    state = ctx["state"]
    beat_length = ctx["beat_length"]
    job_id = str(job["id"])

    await session.execute(
        text(
            "UPDATE render_jobs SET status = 'running', updated_at = now() "
            "WHERE id = :jid AND status = 'queued'"
        ),
        {"jid": job_id},
    )
    await session.commit()

    rendered: list[str] = []
    beat_payloads: list[dict[str, Any]] = []
    beat_map: dict[str, Any] = {}
    beat_types: list[str] = []
    degraded_beats: list[str] = []
    try:
        for index, beat in enumerate(beats, start=1):
            spec = specs_by_beat.get(str(beat["id"]))
            spec_body = (spec or {}).get("spec") or {}
            prev_tail = rendered[-1].strip()[-300:] if rendered else ""
            fingerprints = _format_character_fingerprints(state, spec_body.get("actors"))
            word_guide = length.word_guide(beat_length)

            dramatic = spec_body.get("dramatic_intent") or {}
            dramatic_goal = dramatic.get("dramatic_goal") or beat.get("goal_text") or ""
            info_gap = dramatic.get("information_gap") or ""
            subtext = dramatic.get("dialogue_subtext") or ""
            forbidden = dramatic.get("forbidden_reveals") or spec_body.get("must_not_include") or []
            emotional_shift = dramatic.get("emotional_shift") or (spec_body.get("emotion_turn") or {}).get("shift") or ""

            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是商业网文共创系统的Narrator节点。\n"
                        "写作铁律：\n"
                        "1. 核心任务是戏剧化呈现人物行动与心理，通过潜台词、动作掩饰与情绪转折展现情节张力；\n"
                        "2. 严禁把【禁止透露事项(forbidden_reveals)】提前写出，严格保留信息差与悬念；\n"
                        "3. 【事实清单(facts_to_present)】仅作为世界状态锚点与事实约束，严禁写成机械的事实汇报与清单翻译；\n"
                        f"4. {word_guide}；\n"
                        "5. 保持设定的POV视角，严禁上帝视角说教；\n"
                        "6. 严格遵循各出场角色的语言指纹与性格，严禁千人一面或产生OOC；\n"
                        "7. 若提供了【上一拍结尾衔接】，必须顺承其语境、动作与情绪气口，保证段落行云流水。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"【场景环境】{beat.get('location_name', '当前场景')}\n"
                        f"【戏剧目标】{dramatic_goal}\n"
                        + (f"【情绪转折】{emotional_shift}\n" if emotional_shift else "")
                        + (f"【信息差与认知】{info_gap}\n" if info_gap else "")
                        + (f"【潜台词与行动掩饰】{subtext}\n" if subtext else "")
                        + (f"【严禁提前透露】{', '.join(forbidden)}\n" if forbidden else "")
                        + f"【本Beat序号与类型】Beat #{beat.get('seq')}, {beat.get('beat_type')}\n"
                        + f"【本Beat概要】{beat.get('delta_summary') or ''}\n"
                        + (f"【出场角色语言指纹】\n{fingerprints}\n" if fingerprints else "")
                        + (
                            f"【上一拍结尾衔接】\n...{prev_tail}\n"
                            "（请顺承上一拍语境与动作，自然衔接，严禁产生镜头断层）\n"
                            if prev_tail
                            else ""
                        )
                        + f"【渲染规格(BeatRenderSpec)】\n{json_dumps(spec_body)}\n"
                        f"请写出本Beat正文段落："
                    ),
                },
            ]

            res = await model_gateway.invoke(
                node="narrator",
                task_name="正文分段渲染 (Narrator)",
                messages=messages,
                project_id=project_id,
                chapter_id=chapter_id,
                beat_id=str(beat["id"]),
                user_id=user_id,
                session=session,
                prompt_template="beat_render",
                prompt_version="v1",
                render_job_id=job_id,
                fallback_fn=lambda b=beat, s=spec_body: fake_llm.render_beat(
                    b, b, state, s, target_words=beat_length["beat_words"]
                ),
            )
            content = res.content
            if not content.strip():
                raise HardValidationFailed(
                    "model returned empty prose for a Beat; chapter was not written",
                    details={"beat_id": str(beat["id"]), "model": res.model},
                )

            rendered.append(content)
            beat_types.append(str(beat.get("beat_type")))
            if res.fallback:
                # Real model failed and the local fake wrote this beat. The text
                # is a placeholder, not authored prose: record it and block
                # finalize instead of shipping it silently.
                degraded_beats.append(str(beat["id"]))
            beat_map[str(beat["id"])] = {
                "seq": beat["seq"],
                "beat_type": beat["beat_type"],
                "spec_id": str(spec["id"]) if spec else None,
                "chars": len(content),
            }
            beat_payloads.append(
                {
                    "beat_id": str(beat["id"]),
                    "spec_id": spec.get("id") if spec else None,
                    "spec_version": spec.get("spec_version") if spec else None,
                    "content": content,
                    "model": res.model,
                    # Cost attribution: the run row links back to the exact
                    # `usage_records` row this Beat's call produced.
                    "usage_record_id": res.usage_record_id,
                }
            )
            # Persist progress so the UI can show "3/8 拍" during a render that
            # takes minutes, and flush the usage row the gateway wrote. Both go
            # out before the next (slow) model call, releasing the connection.
            await session.execute(
                text(
                    "UPDATE render_jobs SET payload = payload || CAST(:payload AS JSONB), "
                    "updated_at = now() WHERE id = :jid"
                ),
                {
                    "jid": job_id,
                    "payload": json_dumps({"beats_done": index}),
                },
            )
            await session.commit()
    except Exception:
        await session.rollback()
        await _mark_render_job_failed(session, project_id, job_id, "generation_failed")
        raise

    # ---- persist the result in one short transaction ----
    precheck = await fetch_one(
        session,
        "SELECT status FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if (precheck or {}).get("status") in {"finalized", "published", "invalidated"}:
        await _mark_render_job_failed(
            session, project_id, job_id, "chapter_became_immutable"
        )
        raise Conflict(
            "chapter became immutable while rendering; discard this render",
            details={"chapter_id": chapter_id, "status": (precheck or {}).get("status")},
        )

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        locked_chapter = await _chapter(session, project_id, chapter_id)
        if locked_chapter["status"] in {"finalized", "published", "invalidated"}:
            raise Conflict(
                "chapter became immutable while rendering; discard this render",
                details={
                    "chapter_id": chapter_id,
                    "status": locked_chapter["status"],
                },
            )

        version_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(version), 0) AS v FROM chapter_versions WHERE chapter_id = :cid",
            cid=chapter_id,
        )
        next_version = int(version_row["v"]) + 1
        await session.execute(
            text(
                "UPDATE chapter_versions SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        chapter_version = await fetch_one(
            session,
            """
            INSERT INTO chapter_versions
                (chapter_id, project_id, version, content, word_count, state_version,
                 beat_map, is_current, render_params, plan_version_id)
            VALUES
                (:cid, :pid, :version, '', 0, :state_version, '{}'::jsonb, TRUE,
                 CAST(:params AS JSONB), :plan)
            RETURNING *
            """,
            cid=chapter_id,
            pid=project_id,
            version=next_version,
            state_version=int(project["state_version"]),
            params=json_dumps(
                {
                    "mode": (
                        "fake"
                        if model_config_manager.get_config().provider == "fake"
                        else "model"
                    ),
                    "provider": model_config_manager.get_config().provider,
                    "beats": len(beats),
                }
            ),
            plan=project.get("current_plan_version_id"),
        )
        chapter_version_id = str(chapter_version["id"])

        await session.execute(
            text(
                "UPDATE beat_render_runs SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        for payload in beat_payloads:
            await session.execute(
                text(
                    """
                    INSERT INTO beat_render_runs
                        (render_job_id, project_id, chapter_id, beat_id, spec_id,
                         spec_version, state_version, content, model, prompt_template,
                         prompt_version, usage_record_id, is_current, chapter_version_id)
                    VALUES
                        (:job, :pid, :cid, :bid, :spec, :spec_version, :state_version,
                         :content, :model, 'beat_render', 'v1', :usage, TRUE, :version)
                    """
                ),
                {
                    "job": job_id,
                    "pid": project_id,
                    "cid": chapter_id,
                    "bid": payload["beat_id"],
                    "spec": payload["spec_id"],
                    "spec_version": payload["spec_version"],
                    "state_version": int(project["state_version"]),
                    "content": payload["content"],
                    "model": payload["model"],
                    "usage": payload.get("usage_record_id"),
                    "version": chapter_version_id,
                },
            )

        full_text = "\n\n".join(rendered)
        word_count = count_words(full_text)
        await session.execute(
            text(
                "UPDATE chapter_versions SET content = :content, word_count = :wc, "
                "beat_map = CAST(:map AS JSONB), "
                "render_params = render_params || CAST(:params AS JSONB) WHERE id = :vid"
            ),
            {
                "content": full_text,
                "wc": word_count,
                "map": json_dumps(beat_map),
                "params": json_dumps(
                    {"degraded": True, "degraded_beats": degraded_beats}
                    if degraded_beats
                    else {"degraded": False}
                ),
                "vid": chapter_version_id,
            },
        )

        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = 'rendered',
                    state_version_before = COALESCE(state_version_before, :sv),
                    state_version_after = :sv,
                    word_count = :wc,
                    updated_at = now()
                WHERE project_id = :pid AND id = :cid
                """
            ),
            {
                "sv": int(project["state_version"]),
                "wc": word_count,
                "pid": project_id,
                "cid": chapter_id,
            },
        )
        # Keep the shelf's word count / last-edited stamp honest.
        await touch_project(session, project_id)
        await session.execute(
            text("DELETE FROM chapter_chunks WHERE project_id = :pid AND chapter_id = :cid"),
            {"pid": project_id, "cid": chapter_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO chapter_chunks
                    (project_id, chapter_id, chunk_seq, content, facts)
                VALUES (:pid, :cid, 1, :content, CAST(:facts AS JSONB))
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "content": full_text,
                "facts": json_dumps([{"beat_id": k, **v} for k, v in beat_map.items()]),
            },
        )
        job = await fetch_one(
            session,
            """
            UPDATE render_jobs
            SET status = 'succeeded', finished_at = now(), updated_at = now(),
                payload = CAST(:payload AS JSONB)
            WHERE id = :jid
            RETURNING *
            """,
            payload=json_dumps(
                {
                    "chapter_version_id": chapter_version_id,
                    "word_count": word_count,
                    "beat_types": beat_types,
                    "degraded": bool(degraded_beats),
                    "degraded_beats": degraded_beats,
                    "beats_total": len(beats),
                    "beats_done": len(beats),
                }
            ),
            jid=job_id,
        )
        chapter_version = await fetch_one(
            session,
            "SELECT * FROM chapter_versions WHERE id = :vid",
            vid=chapter_version_id,
        )

    return {
        "chapter_version": chapter_version,
        "render_job": job,
        "replay": False,
        "degraded": bool(degraded_beats),
        "degraded_beats": degraded_beats,
    }


async def render_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Render a chapter without holding a transaction across model calls.

    A chapter is 5-12 minutes of model time. The old implementation kept a pool
    connection, a write transaction and `pg_advisory_xact_lock` for that whole
    window, so a handful of concurrent renders exhausted the pool and blocked
    every write on the project. The flow is now three phases:

    1. short transaction: validate, reserve a `render_jobs` row;
    2. no transaction: generate Beat prose (progress is committed per Beat);
    3. short transaction: write the new version and runs atomically.

    `POST /render?background=true` runs the same two later phases in a task with
    its own session, because an HTTP request is the wrong owner for a 10-minute
    job: the connection dies with the tab, and nothing is pollable.
    """
    ctx = await _prepare_render(session, project_id, chapter_id, idempotency_key)
    if "replay" in ctx:
        return ctx["replay"]
    return await _run_render_job(session, project_id, chapter_id, user_id, ctx)


async def _run_render_job(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Run a reserved job, and make sure it never stays stuck at `running`.

    `_execute_render` marks its own failure for model errors, but the persist
    phase can still raise after that point: the chapter may turn immutable
    between the precheck and the advisory lock, the version insert can hit a
    DB error, or a background task can be cancelled on shutdown. Any of those
    leaves the row at `running`, and `_prepare_render` answers every retry with
    409 "already in progress" — a job the author can never restart from the UI.
    """
    try:
        return await _execute_render(session, project_id, chapter_id, user_id, ctx)
    except BaseException:
        await session.rollback()
        try:
            await _mark_render_job_failed(
                session, project_id, str(ctx["job"]["id"]), "render_aborted"
            )
        except Exception:  # keep the original failure visible
            logger.exception(
                "could not mark render job failed project=%s job=%s",
                project_id,
                ctx["job"]["id"],
            )
        raise


# Strong references to in-flight background renders. asyncio only keeps weak
# references to tasks, so without this a GC pass can drop a running render.
# Keyed by render_job_id so a cancel request can find the task to cancel.
_BACKGROUND_RENDERS: dict[str, asyncio.Task[Any]] = {}

#: 后台渲染跑在**进程内**的 asyncio task 上：uvicorn --reload、代码热更、进程崩溃
#: 都会让 task 直接消失，但 render_jobs 行会永远停在 running，把整章锁死
#: （「a render is already in progress for this chapter」+ 没有 worker 在跑）。
#: 超过这个时长没有任何进度心跳，就判定 worker 已丢失并回收任务。
RENDER_JOB_STALE_SECONDS = int(os.getenv("RENDER_JOB_STALE_SECONDS", "300"))


async def _reap_stale_job(
    session: AsyncSession, job: dict[str, Any] | None, *, commit: bool = True
) -> bool:
    """把「没有 worker 在跑」的活跃任务标记为失败；返回是否真的回收了。

    只在 `updated_at` 超过 `RENDER_JOB_STALE_SECONDS` 时动手：每渲染完一拍都会
    更新 payload 心跳，所以正常任务不会被误判。

    `commit=False` 用于调用方已经在 `transaction(session)` 里（`_prepare_render`）：
    那时由外层事务落盘，这里提前提交会顺手放掉外层的 advisory xact lock。
    只读路由（轮询 / 读最近任务）必须让它自己提交——请求级 session 关闭时会
    回滚，否则「回收」只存在于本次请求的未提交事务里，刷新页面又是 running。
    """
    if not job or job.get("status") not in {"queued", "running"}:
        return False
    reaped = await fetch_one(
        session,
        """
        UPDATE render_jobs
        SET status = 'failed',
            finished_at = now(),
            updated_at = now(),
            last_error = COALESCE(
                last_error,
                'worker_lost: 后台渲染进程已重启或退出，任务被自动回收'
            )
        WHERE id = :jid AND status IN ('queued', 'running')
          AND updated_at < now() - make_interval(secs => :secs)
        RETURNING id
        """,
        jid=str(job["id"]),
        secs=RENDER_JOB_STALE_SECONDS,
    )
    if reaped:
        task = _BACKGROUND_RENDERS.pop(str(job["id"]), None)
        if task and not task.done():
            task.cancel()
        if commit:
            await session.commit()
        logger.warning(
            "reaped stale render job job=%s chapter=%s (no heartbeat for %ss)",
            job["id"],
            job.get("chapter_id"),
            RENDER_JOB_STALE_SECONDS,
        )
    return bool(reaped)



async def _run_background_render(
    project_id: str,
    chapter_id: str,
    user_id: str,
    ctx: dict[str, Any],
) -> None:
    from app.db.session import SessionLocal

    try:
        async with SessionLocal() as background_session:
            await _run_render_job(
                background_session, project_id, chapter_id, user_id, ctx
            )
    except Exception:
        logger.exception(
            "background render failed project=%s chapter=%s job=%s",
            project_id,
            chapter_id,
            ctx["job"]["id"],
        )


async def start_scene_render_job(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    beats_total: int,
    target_word_count: int | None = None,
    render_mode: str = "polish",
) -> str:
    """给 V3 章节排一个「场景摘要 → 整章正文」的后台任务，返回任务 id。

    复用 `render_jobs` 与同一个轮询 / 终止接口，前端不用多一套进度状态；
    `job_type='render_from_scenes'` 让渲染器知道正文从场景摘要来，而不是逐 beat 生成。
    """
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        active = await fetch_one(
            session,
            """
            SELECT id, status FROM render_jobs
            WHERE project_id = :pid AND chapter_id = :cid
              AND beat_id IS NULL AND status IN ('queued', 'running')
            LIMIT 1
            """,
            pid=project_id,
            cid=chapter_id,
        )
        if active and not await _reap_stale_job(session, active, commit=False):
            raise Conflict(
                "a render is already in progress for this chapter",
                details={
                    "chapter_id": chapter_id,
                    "render_job_id": str(active["id"]),
                    "status": active["status"],
                },
            )
        job = await fetch_one(
            session,
            """
            INSERT INTO render_jobs
                (project_id, chapter_id, job_type, status, attempt,
                 idempotency_key, payload)
            VALUES (:pid, :cid, 'render_from_scenes', 'queued', 1, :key,
                    CAST(:payload AS JSONB))
            RETURNING id
            """,
            pid=project_id,
            cid=chapter_id,
            # 这一条没有幂等键语义（成稿的输入是导演台推演出来的场景摘要，不是
            # beat 规格）：每次点击就是想让作者再写一版，和「重出正文层」同义。
            key=f"render_from_scenes:{uuid_module.uuid4()}",
            payload=json_dumps(
                {
                    "beats_total": beats_total,
                    "beats_done": 0,
                    "target_word_count": target_word_count,
                    "render_mode": render_mode,
                }
            ),
        )

    job_id = str(job["id"])
    task = asyncio.create_task(
        _run_background_scene_render(
            project_id, chapter_id, job_id, target_word_count, render_mode
        )
    )
    _BACKGROUND_RENDERS[job_id] = task
    task.add_done_callback(lambda _t: _BACKGROUND_RENDERS.pop(job_id, None))
    return job_id


async def _run_background_scene_render(
    project_id: str,
    chapter_id: str,
    job_id: str,
    target_word_count: int | None = None,
    render_mode: str = "polish",
) -> None:
    from app.db.session import SessionLocal

    try:
        async with SessionLocal() as background_session:
            await _execute_scene_render(
                background_session,
                project_id,
                chapter_id,
                job_id,
                target_word_count,
                render_mode,
            )
    except Exception:
        logger.exception(
            "scene render failed project=%s chapter=%s job=%s",
            project_id, chapter_id, job_id,
        )


async def _execute_scene_render(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    job_id: str,
    target_word_count: int | None = None,
    render_mode: str = "polish",
) -> None:
    """后台任务体：整章成稿 → 写当前版本 → 任务收尾（成功或失败都落库）。"""
    from app.services import chapter_execution

    async with transaction(session):
        running = await fetch_one(
            session,
            "UPDATE render_jobs SET status = 'running', updated_at = now() "
            "WHERE id = :jid AND status = 'queued' RETURNING id",
            jid=job_id,
        )
    if not running:
        return

    try:
        outcome = await chapter_execution._render_and_store_chapter_prose(
            session,
            project_id,
            chapter_id,
            target_word_count=target_word_count,
            render_mode=render_mode,
        )
    except asyncio.CancelledError:
        # 作者点「终止」：`cancel_render_job` 已经把行写成 cancelled 并取消了
        # 这个 task。这里只把半截状态回滚，不再改任务行——否则会盖掉终止记录。
        await session.rollback()
        raise
    except BaseException as exc:  # noqa: BLE001 - 失败必须落到任务行上
        await session.rollback()
        await _mark_render_job_failed(session, project_id, job_id, f"scene_render_failed: {exc}")
        raise

    async with transaction(session):
        # 用 `RETURNING` 判断有没有写成：作业被终止时行已是 cancelled，
        # 这里不能把它改回 succeeded。
        finished = await fetch_one(
            session,
            """
            UPDATE render_jobs
            SET status = 'succeeded', finished_at = now(), updated_at = now(),
                payload = payload || CAST(:payload AS JSONB)
            WHERE id = :jid AND status = 'running'
            RETURNING id
            """,
            jid=job_id,
            payload=json_dumps(
                {
                    "chapter_version_id": outcome["chapter_version_id"],
                    "word_count": outcome["word_count"],
                    "beats_done": outcome["beats_total"],
                    "beats_total": outcome["beats_total"],
                    "degraded": False,
                }
            ),
        )
    if finished is None:
        logger.warning(
            "scene render finished after the job was cancelled job=%s chapter=%s",
            job_id, chapter_id,
        )


async def start_render_background(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Queue a chapter render and return immediately with a pollable job."""
    ctx = await _prepare_render(session, project_id, chapter_id, idempotency_key)
    if "replay" in ctx:
        return {**ctx["replay"], "queued": False, "idempotency_key": ctx["key"]}

    job = ctx["job"]
    task = asyncio.create_task(
        _run_background_render(project_id, chapter_id, user_id, ctx)
    )
    _BACKGROUND_RENDERS[str(job["id"])] = task
    task.add_done_callback(lambda _t: _BACKGROUND_RENDERS.pop(str(job["id"]), None))
    return {
        "queued": True,
        "render_job_id": str(job["id"]),
        "idempotency_key": ctx["key"],
        "status": job["status"],
        "beats_total": len(ctx["beats"]),
        "beats_done": 0,
    }


async def render_job_status(
    session: AsyncSession, project_id: str, chapter_id: str, job_id: str
) -> dict[str, Any]:
    """Poll one render job: status, per-Beat progress, failure reason."""
    job = await fetch_one(
        session,
        "SELECT * FROM render_jobs WHERE project_id = :pid AND chapter_id = :cid "
        "AND id = :jid",
        pid=project_id,
        cid=chapter_id,
        jid=job_id,
    )
    if not job:
        raise NotFound("render job not found", details={"render_job_id": job_id})
    if await _reap_stale_job(session, job):
        # 轮询也顺手自愈：作者刷新页面就能看到「任务已失败」而不是永远转圈。
        job = await fetch_one(
            session, "SELECT * FROM render_jobs WHERE id = :jid", jid=str(job["id"])
        )
    payload = job.get("payload") or {}
    return _job_view(job, payload)


def _job_view(job: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = payload if payload is not None else (job.get("payload") or {})
    total = int(payload.get("beats_total") or 0)
    done = int(payload.get("beats_done") or 0)
    return {
        "render_job_id": str(job["id"]),
        "status": job["status"],
        "attempt": int(job.get("attempt") or 0),
        "beats_total": total,
        "beats_done": done,
        "progress": (done / total) if total else (1.0 if job["status"] == "succeeded" else 0.0),
        "chapter_version_id": payload.get("chapter_version_id"),
        "word_count": payload.get("word_count"),
        "degraded": bool(payload.get("degraded")),
        "degraded_beats": payload.get("degraded_beats") or [],
        "error": payload.get("error") or job.get("last_error"),
        "created_at": str(job.get("created_at")),
        "updated_at": str(job.get("updated_at")) if job.get("updated_at") else None,
        "finished_at": str(job.get("finished_at")) if job.get("finished_at") else None,
        "stale_after_seconds": RENDER_JOB_STALE_SECONDS,
    }


async def latest_render_job(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any] | None:
    """本章最近一次渲染任务。

    前端把 job_id 存在内存里，刷新页面就丢了——于是「无法查看任务状态」。
    这个接口让 UI 一进页面就能把进度/失败原因捡回来。
    """
    job = await fetch_one(
        session,
        "SELECT * FROM render_jobs WHERE project_id = :pid AND chapter_id = :cid "
        "AND beat_id IS NULL ORDER BY created_at DESC LIMIT 1",
        pid=project_id,
        cid=chapter_id,
    )
    if not job:
        return None
    if await _reap_stale_job(session, job):
        job = await fetch_one(
            session, "SELECT * FROM render_jobs WHERE id = :jid", jid=str(job["id"])
        )
    return _job_view(job)


async def cancel_render_job(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    job_id: str,
    user_id: str,
) -> dict[str, Any]:
    """作者主动终止渲染。

    进程内 task 会被真正取消；如果 worker 已经不在了（reload / 崩溃），这里
    只是把行收尾，效果等同于回收——两种情况下章都不再被锁。
    """
    job = await fetch_one(
        session,
        "SELECT * FROM render_jobs WHERE project_id = :pid AND chapter_id = :cid "
        "AND id = :jid",
        pid=project_id,
        cid=chapter_id,
        jid=job_id,
    )
    if not job:
        raise NotFound("render job not found", details={"render_job_id": job_id})
    if job["status"] not in {"queued", "running"}:
        raise Conflict(
            "render job already finished",
            details={"render_job_id": job_id, "status": job["status"]},
        )

    # 必须显式提交：请求级 session 关闭时会回滚，否则接口回了 200 但行还是
    # running，作者以为停了、下一次渲染又被 409 挡住。
    async with transaction(session):
        cancelled = await fetch_one(
            session,
            """
            UPDATE render_jobs
            SET status = 'cancelled', finished_at = now(), updated_at = now(),
                last_error = 'cancelled_by_author'
            WHERE id = :jid AND status IN ('queued', 'running')
            RETURNING *
            """,
            jid=job_id,
        )
        if not cancelled:
            raise Conflict(
                "render job already finished", details={"render_job_id": job_id}
            )
        await record_event(
            session,
            event_type="render_cancelled",
            user_id=user_id,
            project_id=project_id,
            payload={"chapter_id": chapter_id, "render_job_id": job_id},
        )

    task = _BACKGROUND_RENDERS.pop(job_id, None)
    if task and not task.done():
        task.cancel()
    # 场景成稿的取消要等被取消的那个 task 自己 `await` 到取消点（模型调用）
    # 并把事务回滚掉，再放开时间：否则下一轮渲染会在同一个缓存 ctx 上
    # 与还没退出的旧任务并发跑。源渲染的代码跑在无 await 的持久化段里，
    # 取消是立即生效的，没有这个问题。
    if cancelled.get("job_type") == "render_from_scenes" and task is not None:
        await asyncio.wait({task}, timeout=5)
    return _job_view(cancelled)


async def list_versions(
    session: AsyncSession, project_id: str, chapter_id: str
) -> list[dict[str, Any]]:
    await _chapter(session, project_id, chapter_id)
    return await fetch_all(
        session,
        """
        SELECT id, chapter_id, version, word_count, state_version, is_current,
               plan_version_id, created_at
        FROM chapter_versions
        WHERE project_id = :pid AND chapter_id = :cid
        ORDER BY version DESC
        """,
        pid=project_id,
        cid=chapter_id,
    )


async def get_version(
    session: AsyncSession, project_id: str, chapter_id: str, version_id: str
) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT * FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid AND id = :vid",
        pid=project_id,
        cid=chapter_id,
        vid=version_id,
    )
    if not row:
        raise NotFound("chapter version not found", details={"version_id": version_id})
    return row


async def review_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Review the current chapter text.

    The reviewer call is a model call like any other, so it runs outside the
    write transaction (P0-6). Only the snapshot needed to build the prompt is
    read inside Tx1; the report is written in Tx2 after re-checking that the
    chapter text did not change while the model was thinking.
    """
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "chapter is already finalized",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        if chapter["status"] == "invalidated":
            raise Conflict(
                "chapter was invalidated by rollback; commit a new Delta before review",
                details={"chapter_id": chapter_id},
            )
        version = await fetch_one(
            session,
            "SELECT * FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid "
            "AND is_current",
            pid=project_id,
            cid=chapter_id,
        )
        if not version:
            raise Conflict(
                "chapter has no current rendered version",
                details={"chapter_id": chapter_id},
            )
        beat_map = version.get("beat_map") or {}
        beat_types = [v.get("beat_type") for v in beat_map.values()]

        # 15.8 的「本章规划钩子」在 goals.promised_payoff 上。`chapters` 没有
        # hook_text 列（文档和库都没有），原来读 `chapter.get("hook_text")` 永远
        # 回落成一句通用文案，等于没给校审任何规划信息。
        goal = None
        if chapter.get("goal_id"):
            goal = await fetch_one(
                session,
                "SELECT promised_payoff, hook_type FROM goals "
                "WHERE project_id = :pid AND id = :gid",
                pid=project_id,
                gid=str(chapter["goal_id"]),
            )
        planned_hook = ((goal or {}).get("promised_payoff") or "").strip()
        hook_type = (goal or {}).get("hook_type") or chapter.get("hook_type")
        hook_text = planned_hook or "章末必须留有强悬念、反转或读者期待感"
        version_id = str(version["id"])
        content_text = version["content"] or ""
        messages = [
            {
                "role": "system",
                "content": (
                    "你是商业网文平台的校审专家（Reviewer节点）。\n"
                    "请根据网文商业标准评估章节正文，对hook(悬念/钩子), emotion_fit(情绪拟合), pacing(节奏), "
                    "payoff_density(爽点增量), ooc(角色一致性), water(去水度), pov(视角稳定)进行评分并给出结构化JSON。\n"
                    "在评估【hook】时，请重点核查本章结尾是否有效兑现了大纲预定的悬念钩子；在评估【ooc】时，核查台词是否千人一面。\n\n"
                    "## 输出 JSON Schema\n"
                    "必须严格按下面的结构输出：七个维度的值都是 **0~100 的分数**，不是对象、不是 10 分制；"
                    "`total_score` 必填，是七个维度的算术平均。\n"
                    f"{REVIEWER_JSON_CONTRACT}\n"
                    "只输出合法 JSON 对象（首字符 `{`，尾字符 `}`），不要 Markdown 围栏，不要解释。\n"
                    "维度值里可以附 `verdict` / `evidence` / `deductions` 作为说明，"
                    "但 `score` 必须是数字——校验器只读这个数字。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"【本章预定大纲钩子】{hook_text}\n"
                    f"正文全文（{count_words(content_text)}字）：\n{content_text[:3500]}\n"
                    f"请给出JSON评估结果："
                ),
            },
        ]

    from app.services.chapter_execution import _EXECUTION_STATE_CACHE
    cache_ctx = _EXECUTION_STATE_CACHE.get(f"{project_id}:{chapter_id}")
    rev_v2 = cache_ctx.get("review_result") if cache_ctx else None

    degraded_review = False
    # 只有「确实是 V2 审稿结果」才走缓存捷径；V3 的结果会返回 None，
    # 落到下面照常跑审稿模型（详见 `_review_scores_from_cache` 的说明）。
    validated = _review_scores_from_cache(rev_v2)
    if validated is None:
        res = await model_gateway.invoke(
            node="reviewer",
            messages=messages,
            project_id=project_id,
            chapter_id=chapter_id,
            user_id=user_id,
            session=session,
            prompt_template="chapter_review",
            prompt_version="v1",
            response_format="json_object",
            # 真实模型失败时不再拿 `fake_llm.review_scores` 顶替：假分数是固定的
            # 70~100 分制，会被当成真实判决去放行/拦截正文。fallback 只留给
            # fake provider 自己用（见下方 `is_fake_provider` 分支）。
            fallback_fn=(
                (lambda: fake_llm.review_scores(content_text, [b for b in beat_types if b]))
                if model_config_manager.get_config().provider == "fake"
                else None
            ),
        )
        await session.commit()
        is_fake_provider = model_config_manager.get_config().provider == "fake"
        validated = _coerce_review_scores(res.parsed_json)
        if validated is None:
            # 第一次就是给了 schema 的：还解不了说明模型没按契约输出（常见是
            # JSON 被截断或字段完全跑偏）。带一次显式重试，而不是直接判死。
            retry = await model_gateway.invoke(
                node="reviewer",
                messages=[
                    *messages,
                    {
                        "role": "user",
                        "content": (
                            "上一次输出无法解析。请**只**重新输出一个符合上述 Schema 的 JSON 对象："
                            "`scores` 下七个维度的值必须是 0~100 的数字，`total_score` 必填为七个数的平均。"
                            "不要任何解释文字。"
                        ),
                    },
                ],
                project_id=project_id,
                chapter_id=chapter_id,
                user_id=user_id,
                session=session,
                prompt_template="chapter_review_retry",
                prompt_version="v1",
                response_format="json_object",
            )
            await session.commit()
            validated = _coerce_review_scores(retry.parsed_json)
        if validated is None:
            if is_fake_provider:
                validated = _coerce_review_scores(
                    fake_llm.review_scores(content_text, [b for b in beat_types if b])
                )
            if validated is None:
                # 两次都没解出来：如实报告「这一章没有被评过」，而不是用一个
                # 编出来的分数冒充判决。`model_degraded` 表达的是"评分不可用"，
                # 调用方据此禁止自动放行——这才是失败应有的状态。
                degraded_review = True
                validated = ReviewScores(
                    dimensions={k: 0.0 for k in REVIEW_DIMENSIONS},
                    total_score=0.0,
                    hard_checks={},
                    text_checks={
                        "key_issues": ["审稿模型两次都未按契约返回可解析的评分"],
                    },
                )
    scores = validated.model_dump()

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published", "invalidated"}:
            raise Conflict(
                "chapter became immutable while reviewing; discard this review",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        version = await fetch_one(
            session,
            "SELECT * FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid "
            "AND is_current",
            pid=project_id,
            cid=chapter_id,
        )
        if not version or str(version["id"]) != version_id:
            raise Conflict(
                "chapter text changed while reviewing; re-run review on the current version",
                details={"chapter_id": chapter_id, "chapter_version_id": version_id},
            )
        project = await fetch_one(
            session,
            "SELECT p.id, p.state_version, p.platform_id, p.chapter_word_target, "
            "pp.review_pass_score, "
            "pp.chapter_word_min, pp.chapter_word_max "
            "FROM projects p LEFT JOIN platform_profiles pp ON pp.id = p.platform_id "
            "WHERE p.id = :pid",
            pid=project_id,
        )

        hard_checks = dict(scores.get("hard_checks") or {})
        hard_checks["state_version_matches"] = int(version["state_version"]) == int(
            project["state_version"]
        )
        # FR-ONB-08 字数硬校验：验收区间 = 目标 ±10%（`length.accept_band()`），
        # 平台区间只作参考展示。目标值由本章 preset 决定。
        # 模型自报的 chapter_length 一律覆盖掉 —— 否则审稿模型写一个宽松区间就能把
        # 硬校验架空（v1.3.2 review P0-2）。
        length_plan = length.beat_plan(
            project.get("chapter_word_min"),
            project.get("chapter_word_max"),
            chapter.get("length_preset"),
            preferred_target=project.get("chapter_word_target"),
        )
        words = count_words(version["content"])
        hard_checks["chapter_length"] = {
            "words": words,
            "target_words": length_plan["target_words"],
            "range_min": length_plan["range_min"],
            "range_max": length_plan["range_max"],
            "accept_min": length_plan["accept_min"],
            "accept_max": length_plan["accept_max"],
            "preset": length_plan["preset"],
            "hard": True,
            "in_range": length_plan["accept_min"] <= words <= length_plan["accept_max"],
        }
        if degraded_review:
            hard_checks["model_degraded"] = True
        # 15.8：第二层固定一条「规划钩子兑现」检查。钩子应该在章末落地，
        # 所以先看最后 30% 正文，再退回全文；阈值放宽到 0.4 是刻意的——
        # 这是软检查，宁可漏报也不要因为改了几个字就误判。
        content_text = version["content"] or ""
        tail = content_text[int(len(content_text) * 0.7) :]
        hook_present = True
        hook_evidence = ""
        if planned_hook:
            hook_present = covers(tail, planned_hook, threshold=0.4) or covers(
                content_text, planned_hook
            )
            if not hook_present:
                hook_evidence = content_text[-120:]
        text_checks = dict(scores.get("text_checks") or {})
        text_checks["hook_payoff"] = {
            "planned_hook": planned_hook,
            "hook_type": hook_type,
            "present": hook_present,
            "evidence": hook_evidence,
            "hard": False,
            "note": "" if planned_hook else "本章未配置规划钩子，跳过兑现检查",
        }
        scalar_checks = {
            key: value for key, value in hard_checks.items() if not isinstance(value, dict)
        }
        hard_dict_checks = {
            key: value
            for key, value in hard_checks.items()
            if isinstance(value, dict) and value.get("hard")
        }
        required_checks = {"state_version_matches", "chapter_length"}
        hard_passed = (
            bool(version["content"])
            # `all([])` used to be True: an empty hard_checks dict passed the
            # gate. Require the checks the server itself computes.
            and required_checks.issubset(hard_checks.keys())
            and all(bool(value) for value in scalar_checks.values())
            and all(
                bool(value.get("in_range", True)) for value in hard_dict_checks.values()
            )
        )
        pass_score = float((project or {}).get("review_pass_score") or 70)
        passed = bool(hard_passed) and float(scores["total_score"]) >= pass_score

        round_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(round), 0) AS n FROM review_reports "
            "WHERE chapter_version_id = :vid",
            vid=version["id"],
        )
        round_no = int(round_row["n"]) + 1
        report = await fetch_one(
            session,
            """
            INSERT INTO review_reports
                (chapter_id, chapter_version_id, round, profile_snapshot, hard_checks,
                 hard_passed, text_checks, total_score, dimensions, passed, project_id,
                 state_version)
            VALUES
                (:cid, :vid, :round, CAST(:profile AS JSONB), CAST(:hard AS JSONB),
                 :hard_passed, CAST(:text AS JSONB), :score, CAST(:dims AS JSONB),
                 :passed, :pid, :state_version)
            RETURNING *
            """,
            cid=chapter_id,
            vid=version["id"],
            round=round_no,
            profile=json_dumps(
                {
                    "platform_id": project.get("platform_id"),
                    "review_pass_score": pass_score,
                }
            ),
            hard=json_dumps(hard_checks),
            hard_passed=hard_passed,
            text=json_dumps(text_checks),
            score=scores["total_score"],
            dims=json_dumps(scores["dimensions"]),
            passed=passed,
            pid=project_id,
            state_version=int(project["state_version"]),
        )

        pending_issues: list[dict[str, Any]] = []
        if degraded_review:
            pending_issues.append(
                {
                    "dimension": "other",
                    "severity": "high",
                    "evidence": "真实模型校审失败，报告源于本地降级估分",
                    "fix_instruction": "当前校审报告处于模型降级状态，禁止作为定稿依据。请检查模型配置后重新校审。",
                }
            )
        if not hard_passed:
            pending_issues.append(
                {
                    "dimension": "other",
                    "severity": "high",
                    "evidence": json_dumps(hard_checks),
                    "fix_instruction": "重新渲染当前章，确保正文存在且状态版本一致。",
                }
            )
        dims = scores["dimensions"]
        if planned_hook and not hook_present:
            pending_issues.append(
                {
                    "dimension": "hook",
                    "severity": "high",
                    "evidence": f"规划钩子：{planned_hook}",
                    "fix_instruction": (
                        f"章末没有兑现大纲预定的钩子。把「{planned_hook}」落到结尾，"
                        "或回到导演台调整本章规划后重渲染。"
                    ),
                }
            )
        if dims["water"] < 60:
            pending_issues.append(
                {
                    "dimension": "water",
                    "severity": "medium",
                    "evidence": f"water={dims['water']}",
                    "fix_instruction": "删掉重复的环境描写，增加具体动作。",
                }
            )
        if dims["hook"] < 7:
            pending_issues.append(
                {
                    "dimension": "hook",
                    "severity": "medium",
                    "evidence": f"hook={dims['hook']}",
                    "fix_instruction": "在章末加入更强的未解问题。",
                }
            )
        issues: list[dict[str, Any]] = []
        for issue in pending_issues:
            issues.append(
                await fetch_one(
                    session,
                    """
                    INSERT INTO review_issues
                        (report_id, dimension, severity, evidence, fix_instruction,
                         project_id, chapter_id)
                    VALUES
                        (:rid, :dim, :sev, :evidence, :fix, :pid, :cid)
                    RETURNING *
                    """,
                    rid=report["id"],
                    dim=issue["dimension"],
                    sev=issue["severity"],
                    evidence=issue["evidence"],
                    fix=issue["fix_instruction"],
                    pid=project_id,
                    cid=chapter_id,
                )
            )

        await session.execute(
            text(
                "UPDATE chapters SET status = :status, updated_at = now() "
                "WHERE project_id = :pid AND id = :cid"
            ),
            {
                "status": "reviewing" if passed else "fixing",
                "pid": project_id,
                "cid": chapter_id,
            },
        )

    return {"report": report, "issues": issues}

async def list_reviews(
    session: AsyncSession, project_id: str, chapter_id: str
) -> list[dict[str, Any]]:
    await _chapter(session, project_id, chapter_id)
    reports = await fetch_all(
        session,
        "SELECT * FROM review_reports WHERE project_id = :pid AND chapter_id = :cid "
        "ORDER BY round DESC, created_at DESC",
        pid=project_id,
        cid=chapter_id,
    )
    if not reports:
        return []
    issues = await fetch_all(
        session,
        "SELECT * FROM review_issues WHERE project_id = :pid AND chapter_id = :cid "
        "ORDER BY created_at",
        pid=project_id,
        cid=chapter_id,
    )
    return [{"report": r, "issues": [i for i in issues if str(i["report_id"]) == str(r["id"])]} for r in reports]


async def finalize_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    expected_version_vector: dict[str, Any] | None = None,
) -> dict[str, Any]:
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        chapter = await _chapter(session, project_id, chapter_id)
        # 老项目（迁移前创建）没有契约版本；补一份平台不变量契约，
        # 而不是让 G6 因为「历史没有尺子」永远过不去。
        await contract_service.ensure_system_contract(session, project_id, user_id)
        if chapter["status"] == "finalized":
            raise Conflict("chapter is already finalized", details={"chapter_id": chapter_id})
        if chapter["status"] == "invalidated":
            raise Conflict(
                "chapter was invalidated by rollback; commit a new Delta before finalizing",
                details={"chapter_id": chapter_id},
            )
        version = await fetch_one(
            session,
            "SELECT * FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid "
            "AND is_current",
            pid=project_id,
            cid=chapter_id,
        )
        if not version:
            raise Conflict(
                "chapter has no current rendered version",
                details={"chapter_id": chapter_id},
            )
        render_params = version.get("render_params") or {}
        if isinstance(render_params, dict) and render_params.get("degraded"):
            raise Conflict(
                "current chapter version contains fallback (fake) prose; re-render before finalizing",
                details={
                    "chapter_version_id": str(version["id"]),
                    "degraded_beats": render_params.get("degraded_beats") or [],
                },
            )
        report = await fetch_one(
            session,
            "SELECT * FROM review_reports WHERE project_id = :pid AND chapter_version_id = :vid "
            "AND passed ORDER BY round DESC LIMIT 1",
            pid=project_id,
            vid=version["id"],
        )
        if not report:
            raise Conflict(
                "finalize requires a passing review for the current chapter version",
                details={"chapter_version_id": str(version["id"])},
            )
        hard_checks = report.get("hard_checks") or {}
        if hard_checks.get("model_degraded"):
            raise Conflict(
                "latest review report was generated via degraded fallback; cannot finalize based on degraded review. Please re-run review with an active model.",
                details={"chapter_version_id": str(version["id"])},
            )

        project = await fetch_one(
            session,
            "SELECT id, state_version, current_branch, current_plan_version_id "
            "FROM projects WHERE id = :pid",
            pid=project_id,
        )

        # G6 定稿闸：硬规则全过 + 结构要求达标或已豁免 + 软问题已记录 + 版本向量一致。
        # 顺序上先校验版本向量：依赖变了就不该继续写定稿记录，否则会留下
        # 「正文、Canon、契约三者不同版本」的假证据。
        vector = await runtime_service.assert_version_vector(
            session, project_id, chapter_id, expected_version_vector
        )
        gate = await contract_service.evaluate_gate(
            session, project_id, chapter_id, gate="G6", persist=True
        )
        if gate["hard_failures"]:
            raise Conflict(
                "定稿被硬规则拦截：" + "、".join(
                    sorted({str(v.get("rule_key")) for v in gate["hard_failures"]})
                ),
                details={"gate": gate, "version_vector": vector},
            )
        if gate["structural_failures"]:
            raise Conflict(
                "定稿被结构要求拦截（可申请豁免）：" + "、".join(
                    sorted({str(v.get("rule_key")) for v in gate["structural_failures"]})
                ),
                details={"gate": gate, "version_vector": vector},
            )
        if not gate["contract_confirmed"]:
            raise Conflict(
                "尚未确认叙事契约，无法按 G6 定稿",
                details={"version_vector": vector},
            )

        state = await load_state(session, project_id)
        snapshot = await fetch_one(
            session,
            """
            INSERT INTO state_snapshots
                (project_id, chapter_id, state_version, branch_no,
                 snapshot_schema_version, checksum, snapshot, kind, plan_version_id)
            VALUES
                (:pid, :cid, :version, :branch, 1, :checksum, CAST(:snapshot AS JSONB),
                 'chapter_finalize', :plan)
            ON CONFLICT (project_id, branch_no, state_version, kind) DO NOTHING
            RETURNING id
            """,
            pid=project_id,
            cid=chapter_id,
            version=int(project["state_version"]),
            branch=int(project["current_branch"]),
            checksum=checksum(state),
            snapshot=json_dumps(state),
            plan=project.get("current_plan_version_id"),
        )
        if not snapshot:
            snapshot = await fetch_one(
                session,
                "SELECT id FROM state_snapshots WHERE project_id = :pid AND branch_no = :branch "
                "AND state_version = :version",
                pid=project_id,
                branch=int(project["current_branch"]),
                version=int(project["state_version"]),
            )

        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = 'finalized',
                    state_version_after = :sv,
                    recap = :recap,
                    updated_at = now()
                WHERE project_id = :pid AND id = :cid
                """
            ),
            {
                "sv": int(project["state_version"]),
                "recap": (version["content"] or "")[:200],
                "pid": project_id,
                "cid": chapter_id,
            },
        )
        await touch_project(session, project_id)

        # 写定稿记录之前，先让「当前章节将进入 finalized」对投影可见：
        # 定稿记录的校验和必须等于提交后的一次真实重算。
        await session.execute(
            text(
                "SELECT set_config('noveldirector.in_finalize', 'on', true), "
                "set_config('noveldirector.finalize_chapter_no', :no, true)"
            ),
            {"no": str(vector.get("chapter_no") or "")},
        )
        runtime = await runtime_service.get_runtime(
            session,
            project_id,
            ensure=False,
            chapter_no_hint=vector.get("chapter_no"),
        )
        runtime_checksum = runtime["meta"]["checksum"]
        # 这里不是「本次求值恰好命中哪几条」，而是「本章受哪些豁免保护」——
        # 一张没被触发到的豁免也是解释这章为什么能过的证据，必须一起留档。
        governing = await contract_service.governing_waivers(session, project_id, chapter_id)
        finalization = await fetch_one(
            session,
            """
            INSERT INTO chapter_finalizations
                (project_id, chapter_id, chapter_version_id, chapter_no,
                 state_version, branch_no, contract_version, baseline_version,
                 reducer_version, narrative_reducer_version, runtime_checksum,
                 review_round, gate_result, gate_result_id, waivers, created_by)
            VALUES
                (:pid, :cid, :vid, :chapter_no, :sv, :branch, :contract,
                 :baseline, :reducer, :nreducer, :checksum, :round,
                 CAST(:gate AS JSONB), :gate_result_id, CAST(:waivers AS JSONB), :uid)
            ON CONFLICT (project_id, chapter_id, chapter_version_id) DO NOTHING
            RETURNING id
            """,
            pid=project_id,
            cid=chapter_id,
            vid=version["id"],
            chapter_no=vector.get("chapter_no"),
            sv=int(project["state_version"]),
            branch=int(project["current_branch"]),
            contract=int(vector["contract_version"]),
            baseline=int(vector["baseline_version"]),
            reducer=int(vector["reducer_version"]),
            nreducer=int(vector["narrative_reducer_version"]),
            checksum=runtime_checksum,
            round=int(report["round"]),
            gate=json_dumps(gate),
            gate_result_id=gate.get("gate_result_id"),
            waivers=json_dumps([str(row["id"]) for row in governing]),
            uid=user_id,
        )

        # 事务内 outbox：看板/索引/向量库由消费者重建，允许重复消费。
        # 不用「提交后再发通知」——那正是「库成功、通知丢了」的来源。
        await session.execute(
            text(
                """
                INSERT INTO outbox_events (project_id, topic, payload)
                VALUES (:pid, 'chapter.finalized', CAST(:payload AS JSONB))
                """
            ),
            {
                "pid": project_id,
                "payload": json_dumps(
                    {
                        "chapter_id": chapter_id,
                        "chapter_version_id": str(version["id"]),
                        "state_version": int(project["state_version"]),
                        "branch_no": int(project["current_branch"]),
                        "contract_version": int(vector["contract_version"]),
                        "baseline_version": int(vector["baseline_version"]),
                        "runtime_checksum": runtime_checksum,
                    }
                ),
            },
        )

        await record_event(
            session,
            event_type="chapter_finalized",
            user_id=user_id,
            project_id=project_id,
            payload={
                "chapter_id": chapter_id,
                "chapter_version_id": str(version["id"]),
                "chapter_version": int(version["version"]),
                "state_version": int(project["state_version"]),
                "branch_no": int(project["current_branch"]),
                "review_round": int(report["round"]),
                "word_count": int(chapter.get("word_count") or 0),
            },
        )

        # 同步写入 canon_events，让正典与依赖看板即时可见定稿里程碑事件
        try:
            from app.services.arch_v2 import canon as canon_v2

            existing_canon = await fetch_one(
                session,
                "SELECT id FROM canon_events WHERE project_id = :pid AND chapter_id = :cid AND status = 'committed' LIMIT 1",
                pid=project_id,
                cid=chapter_id,
            )
            if not existing_canon:
                chap_no = int(vector.get("chapter_no") or chapter.get("chapter_no") or 0)
                recap_text = (version.get("content") or "").strip()[:150]
                await canon_v2.record_event(
                    session,
                    project_id,
                    chapter_no=chap_no,
                    chapter_id=chapter_id,
                    event_type="chapter_finalize",
                    description=f"第{chap_no}章正式定稿入库：{recap_text}...",
                    status="committed",
                )
        except Exception as exc:
            logger.warning("定稿写入 canon_events 异常: %s", exc)

    return {
        "chapter_id": chapter_id,
        "status": "finalized",
        "chapter_version_id": str(version["id"]),
        "snapshot_id": str(snapshot["id"]) if snapshot else None,
        "finalization_id": str(finalization["id"]) if finalization else None,
        "version_vector": vector,
        "waived": gate.get("waived") or [],
        # 本次定稿受哪些豁免保护（理由另存在定稿记录里）。
        "waiver_ids": sorted({str(row["id"]) for row in governing}),
        "checksum": runtime_checksum,
        "state_version": int(project["state_version"]),
        "chapter_no": vector.get("chapter_no"),
        "baseline_version": vector["baseline_version"],
        "reducer_version": vector["reducer_version"],
        "narrative_reducer_version": vector["narrative_reducer_version"],
        "branch_no": vector["branch_no"],
        "last_event_seq": vector["last_event_seq"],
    }


async def _rebuild_chapter_content(
    session: AsyncSession, project_id: str, chapter_id: str
) -> tuple[str, int]:
    """Rebuild chapter text from all current beat_render_runs."""
    runs = await fetch_all(
        session,
        """
        SELECT r.content, b.seq AS beat_seq, s.seq AS scene_seq
        FROM beat_render_runs r
        JOIN beats b ON b.id = r.beat_id
        JOIN scenes s ON s.id = b.scene_id
        WHERE r.project_id = :pid AND r.chapter_id = :cid AND r.is_current
        ORDER BY s.seq, b.seq
        """,
        pid=project_id,
        cid=chapter_id,
    )
    pieces = [r["content"].strip() for r in runs if r.get("content")]
    combined = "\n\n".join(pieces)
    words = count_words(combined)

    await session.execute(
        text(
            """
            UPDATE chapter_versions
            SET content = :content, word_count = :words
            WHERE project_id = :pid AND chapter_id = :cid AND is_current
            """
        ),
        {"content": combined, "words": words, "pid": project_id, "cid": chapter_id},
    )
    return combined, words


async def _clone_chapter_version(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    state_version: int,
    skip_beat_id: str | None = None,
    source: str = "rerender",
    reason: str = "beat_rerender",
    extra_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fork the current chapter version into a new one, copying current takes.

    A single-Beat re-render still produces a new chapter version: prose history
    is append-only (versioning.md), so the previous text must stay readable.
    """
    current = await fetch_one(
        session,
        "SELECT * FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid "
        "AND is_current",
        pid=project_id,
        cid=chapter_id,
    )
    runs = await fetch_all(
        session,
        "SELECT * FROM beat_render_runs WHERE project_id = :pid AND chapter_id = :cid "
        "AND is_current ORDER BY created_at",
        pid=project_id,
        cid=chapter_id,
    )
    max_version = await fetch_one(
        session,
        "SELECT COALESCE(MAX(version), 0) AS v FROM chapter_versions "
        "WHERE project_id = :pid AND chapter_id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    new_no = int((max_version or {}).get("v") or 0) + 1

    if current:
        await session.execute(
            text(
                "UPDATE chapter_versions SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        await session.execute(
            text(
                "UPDATE beat_render_runs SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )

    version = await fetch_one(
        session,
        """
        INSERT INTO chapter_versions
            (chapter_id, project_id, version, content, word_count, state_version,
             beat_map, is_current, render_params, plan_version_id, source)
        VALUES
            (:cid, :pid, :version, :content, :words, :sv, CAST(:beat_map AS JSONB),
             TRUE, CAST(:params AS JSONB),
             (SELECT current_plan_version_id FROM projects WHERE id = :pid), :source)
        RETURNING *
        """,
        cid=chapter_id,
        pid=project_id,
        version=new_no,
        content=(current or {}).get("content") or "",
        words=int((current or {}).get("word_count") or 0),
        sv=state_version,
        beat_map=json_dumps((current or {}).get("beat_map") or {}),
        source=source,
        params=json_dumps(
            {
                "mode": (
                    "fake"
                    if model_config_manager.get_config().provider == "fake"
                    else "model"
                ),
                "parent_version": int(current["version"]) if current else None,
                "reason": reason,
                **(extra_params or {}),
            }
        ),
    )

    for run in runs:
        if skip_beat_id and str(run["beat_id"]) == str(skip_beat_id):
            continue
        await session.execute(
            text(
                """
                INSERT INTO beat_render_runs
                    (render_job_id, project_id, chapter_id, beat_id, spec_id,
                     spec_version, state_version, content, model, prompt_template,
                     prompt_version, usage_record_id, is_current, chapter_version_id)
                VALUES
                    (:job, :pid, :cid, :bid, :spec, :spec_version, :sv, :content,
                     :model, :template, :pv, :usage, TRUE, :version)
                """
            ),
            {
                "job": run["render_job_id"],
                "pid": project_id,
                "cid": chapter_id,
                "bid": run["beat_id"],
                "spec": run.get("spec_id"),
                "spec_version": run.get("spec_version"),
                "sv": int(run.get("state_version") or state_version),
                "content": run["content"],
                "model": run.get("model"),
                "template": run.get("prompt_template"),
                "pv": run.get("prompt_version"),
                "usage": run.get("usage_record_id"),
                "version": version["id"],
            },
        )
    return version


async def _assert_rerender_budget(
    session: AsyncSession, project_id: str, chapter_id: str, beat_id: str
) -> None:
    """Cost breaker before spending another Narrator call (PRD cost guardrail).

    Two independent limits:

    * ``settings.max_render_rounds`` — extra takes a single Beat may get. A
      Beat starts with one run, so ``runs > max_render_rounds`` means the
      allowance is used up.
    * ``settings.max_chapter_rerenders`` — re-render rounds for the whole
      chapter, counted as chapter versions beyond the first.
    """
    beat_runs = await fetch_one(
        session,
        "SELECT count(*) AS n FROM beat_render_runs "
        "WHERE project_id = :pid AND beat_id = :bid",
        pid=project_id,
        bid=beat_id,
    )
    runs = int((beat_runs or {}).get("n") or 0)
    if runs > settings.max_render_rounds:
        logger.warning(
            "beat re-render budget exhausted beat=%s runs=%s limit=%s",
            beat_id,
            runs,
            settings.max_render_rounds,
        )
        raise Conflict(
            "beat re-render budget exhausted; adopt an existing take instead",
            details={
                "beat_id": beat_id,
                "render_runs": runs,
                "limit": settings.max_render_rounds,
            },
        )

    versions = await fetch_one(
        session,
        "SELECT count(*) AS n FROM chapter_versions "
        "WHERE project_id = :pid AND chapter_id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    extra_rounds = max(0, int((versions or {}).get("n") or 0) - 1)
    if extra_rounds >= settings.max_chapter_rerenders:
        logger.warning(
            "chapter re-render budget exhausted chapter=%s rounds=%s limit=%s",
            chapter_id,
            extra_rounds,
            settings.max_chapter_rerenders,
        )
        raise Conflict(
            "chapter re-render budget exhausted; roll back or finalize instead",
            details={
                "chapter_id": chapter_id,
                "rerender_rounds": extra_rounds,
                "limit": settings.max_chapter_rerenders,
            },
        )


async def rerender_beat(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    beat_id: str,
    style_preference: str = "standard",
    custom_instruction: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Generate an alternative take for a single beat."""
    beat = await fetch_one(
        session,
        """
        SELECT b.*, s.location_name, s.goal_text, s.conflict, s.summary AS scene_summary
        FROM beats b JOIN scenes s ON s.id = b.scene_id
        WHERE b.project_id = :pid AND b.chapter_id = :cid AND b.id = :bid
        """,
        pid=project_id,
        cid=chapter_id,
        bid=beat_id,
    )
    if not beat:
        raise NotFound("beat not found", details={"beat_id": beat_id})

    chapter = await _chapter(session, project_id, chapter_id)
    if chapter["status"] in {"finalized", "published"}:
        raise Conflict(
            "finalized chapter is immutable; roll back before re-rendering a beat",
            details={"chapter_id": chapter_id, "status": chapter["status"]},
        )
    if chapter["status"] == "invalidated":
        raise Conflict(
            "chapter was invalidated by rollback; commit a new Delta before re-rendering",
            details={"chapter_id": chapter_id},
        )

    await _assert_rerender_budget(session, project_id, chapter_id, beat_id)

    project = await fetch_one(
        session, "SELECT id, state_version, current_branch FROM projects WHERE id = :pid", pid=project_id
    )

    spec = await fetch_one(
        session,
        """
        SELECT s.* FROM beat_render_specs s
        WHERE s.project_id = :pid AND s.beat_id = :bid AND s.is_current
        """,
        pid=project_id,
        bid=beat_id,
    )
    if not spec:
        raise Conflict(
            "beat has no current render spec; commit a Delta first",
            details={"beat_id": beat_id},
        )
    spec_body = spec.get("spec") or {}

    style_prompts = {
        "standard": "保持叙事流畅，兼顾环境描写与人物互动。",
        "more_dramatic": "强化角色内心情绪张力与环境压迫感，渲染极致氛围。",
        "more_action": "动作与打斗描写强化，短句发力，拳拳到肉，节奏极其凌厉。",
        "more_dialogue": "以针锋相对的台词对白主导，字里行间交锋试探，突出人物气场。",
        "faster_pace": "删繁就简，极速推进事件进程，突出即时反转与结果冲击。",
    }
    style_guide = style_prompts.get(style_preference, style_prompts["standard"])
    if custom_instruction:
        style_guide += f"\n创作者额外要求：{custom_instruction}"

    prev_beat_run = await fetch_one(
        session,
        """
        SELECT r.content
        FROM beat_render_runs r
        JOIN beats b ON b.id = r.beat_id
        WHERE r.project_id = :pid AND r.chapter_id = :cid
          AND b.seq < :current_seq AND r.is_current
        ORDER BY b.seq DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
        current_seq=int(beat.get("seq") or 1),
    )
    prev_tail = (
        prev_beat_run["content"].strip()[-300:]
        if prev_beat_run and prev_beat_run.get("content")
        else ""
    )
    state = await load_state(session, project_id)
    fingerprints = _format_character_fingerprints(state, spec_body.get("actors"))

    dramatic = spec_body.get("dramatic_intent") or {}
    dramatic_goal = dramatic.get("dramatic_goal") or beat.get("goal_text") or ""
    info_gap = dramatic.get("information_gap") or ""
    subtext = dramatic.get("dialogue_subtext") or ""
    forbidden = dramatic.get("forbidden_reveals") or spec_body.get("must_not_include") or []
    emotional_shift = dramatic.get("emotional_shift") or (spec_body.get("emotion_turn") or {}).get("shift") or ""

    system_prompt = (
        "你是商业网文共创系统的Narrator节点。\n"
        "写作铁律：\n"
        "1. 核心任务是戏剧化呈现人物行动与心理，通过潜台词、动作掩饰与情绪转折展现情节张力；\n"
        "2. 严禁把【禁止透露事项(forbidden_reveals)】提前写出，严格保留信息差与悬念；\n"
        "3. 【事实清单(facts_to_present)】仅作为世界状态锚点与事实约束，严禁写成机械的事实汇报；\n"
        f"4. 修辞风格调整：{style_guide}\n"
        "5. 字数控制在250-500字之间，符合中文商业网文习惯；\n"
        "6. 严格遵循各出场角色的语言指纹与性格，严禁千人一面或产生OOC；\n"
        "7. 若提供了【上一拍结尾衔接】，必须顺承其语境、动作与情绪气口，保证段落行云流水。\n"
        "请直接输出正文段落，不要包含任何前缀或解释。"
    )

    user_prompt = (
        f"【场景环境】{beat.get('location_name', '当前场景')}\n"
        f"【戏剧目标】{dramatic_goal}\n"
        + (f"【情绪转折】{emotional_shift}\n" if emotional_shift else "")
        + (f"【信息差与认知】{info_gap}\n" if info_gap else "")
        + (f"【潜台词与行动掩饰】{subtext}\n" if subtext else "")
        + (f"【严禁提前透露】{', '.join(forbidden)}\n" if forbidden else "")
        + f"【本Beat序号与类型】Beat #{beat.get('seq')}, {beat.get('beat_type')}\n"
        + f"【本Beat概要】{beat.get('delta_summary', '')}\n"
        + (f"【出场角色语言指纹】\n{fingerprints}\n" if fingerprints else "")
        + (f"【上一拍结尾衔接】\n...{prev_tail}\n（请顺承上一拍语境与动作，自然衔接，严禁产生镜头断层）\n" if prev_tail else "")
        + f"【BeatRenderSpec】\n{json_dumps(spec_body)}"
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    res = await model_gateway.invoke(
        node="narrator",
        task_name="正文单段重写 (Narrator)",
        messages=messages,
        project_id=project_id,
        chapter_id=chapter_id,
        beat_id=beat_id,
        user_id=user_id or "",
        session=session,
        prompt_template="beat_rerender",
        prompt_version="v1",
        render_job_id=None,
        fallback_fn=lambda: fake_llm.render_beat(beat, beat, state, spec_body),
    )

    content = res.content.strip()
    if not content:
        # Never substitute a canned sentence for missing prose: it used to land
        # in the chapter, pass review and reach the export file unnoticed.
        raise HardValidationFailed(
            "model returned empty prose; nothing was written",
            details={
                "beat_id": beat_id,
                "model": res.model,
                "fallback": bool(res.fallback),
                "error": res.error,
            },
        )

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        # Re-check inside the lock: the chapter may have been finalized while
        # the model was generating.
        locked_chapter = await _chapter(session, project_id, chapter_id)
        if locked_chapter["status"] in {"finalized", "published", "invalidated"}:
            raise Conflict(
                "chapter became immutable while re-rendering; discard this take",
                details={"chapter_id": chapter_id, "status": locked_chapter["status"]},
            )
        # Find active render_job or create a standalone rerender job
        key = _deterministic_key(
            "rerender",
            project_id,
            chapter_id,
            beat_id,
            int(project["state_version"]),
            style_preference,
            custom_instruction or "",
        )
        existing_job = await fetch_one(
            session,
            "SELECT * FROM render_jobs WHERE project_id = :pid AND idempotency_key = :key "
            "AND status = 'succeeded'",
            pid=project_id,
            key=key,
        )
        if existing_job:
            existing_run = await fetch_one(
                session,
                "SELECT * FROM beat_render_runs WHERE project_id = :pid AND render_job_id = :jid "
                "ORDER BY created_at DESC LIMIT 1",
                pid=project_id,
                jid=existing_job["id"],
            )
            if existing_run:
                return {
                    "run_id": str(existing_run["id"]),
                    "beat_id": beat_id,
                    "chapter_version_id": str(existing_run.get("chapter_version_id")),
                    "content": existing_run["content"],
                    "model": existing_run.get("model"),
                    "style_preference": style_preference,
                    "is_current": bool(existing_run.get("is_current")),
                    "created_at": str(existing_run["created_at"]),
                    "replay": True,
                    "degraded": bool(res.fallback),
                }
        job = await fetch_one(
            session,
            """
            INSERT INTO render_jobs
                (project_id, chapter_id, job_type, beat_id, status, attempt, idempotency_key, payload)
            VALUES
                (:pid, :cid, 'rerender_beat', :bid, 'succeeded', 1, :key, :payload)
            RETURNING *
            """,
            pid=project_id,
            cid=chapter_id,
            bid=beat_id,
            key=key,
            payload=json_dumps(
                {
                    "style_preference": style_preference,
                    "custom_instruction": custom_instruction,
                    "degraded": bool(res.fallback),
                }
            ),
        )

        version = await _clone_chapter_version(
            session,
            project_id,
            chapter_id,
            state_version=int(project["state_version"]),
            skip_beat_id=beat_id,
            extra_params={
                "degraded": bool(res.fallback),
                "degraded_beats": [beat_id] if res.fallback else [],
            },
        )

        run = await fetch_one(
            session,
            """
            INSERT INTO beat_render_runs
                (render_job_id, project_id, chapter_id, beat_id, spec_id, spec_version,
                 state_version, content, model, prompt_template, prompt_version,
                 usage_record_id, is_current, chapter_version_id)
            VALUES
                (:job_id, :pid, :cid, :bid, :spec_id, :spec_version,
                 :sv, :content, :model, 'rerender_beat', '1.0',
                 :usage_id, TRUE, :version)
            RETURNING *
            """,
            job_id=job["id"],
            pid=project_id,
            cid=chapter_id,
            bid=beat_id,
            spec_id=spec.get("id"),
            spec_version=spec.get("spec_version"),
            sv=int(project["state_version"]),
            content=content,
            model=res.model,
            usage_id=res.usage_record_id,
            version=version["id"],
        )

        # Re-assemble chapter version content
        await _rebuild_chapter_content(session, project_id, chapter_id)

    return {
        "run_id": str(run["id"]),
        "beat_id": beat_id,
        "chapter_version_id": str(version["id"]),
        "chapter_version": int(version["version"]),
        "content": content,
        "model": res.model,
        "style_preference": style_preference,
        "is_current": True,
        "degraded": bool(res.fallback),
        "created_at": str(run["created_at"]),
    }


async def list_beat_takes(
    session: AsyncSession, project_id: str, beat_id: str
) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id AS run_id, beat_id, spec_version, content, model, is_current, created_at
        FROM beat_render_runs
        WHERE project_id = :pid AND beat_id = :bid
        ORDER BY created_at DESC
        """,
        pid=project_id,
        bid=beat_id,
    )


async def adopt_beat_take(
    session: AsyncSession, project_id: str, chapter_id: str, beat_id: str, run_id: str
) -> dict[str, Any]:
    run = await fetch_one(
        session,
        "SELECT * FROM beat_render_runs WHERE project_id = :pid AND chapter_id = :cid "
        "AND beat_id = :bid AND id = :rid",
        pid=project_id,
        cid=chapter_id,
        bid=beat_id,
        rid=run_id,
    )
    if not run:
        raise NotFound("beat render run not found", details={"run_id": run_id})

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "finalized chapter is immutable; roll back before adopting another take",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        if chapter["status"] == "invalidated":
            raise Conflict(
                "chapter was invalidated by rollback; commit a new Delta before adopting a take",
                details={"chapter_id": chapter_id},
            )
        current = await fetch_one(
            session,
            "SELECT id FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid "
            "AND is_current",
            pid=project_id,
            cid=chapter_id,
        )
        if not current:
            raise Conflict(
                "chapter has no current rendered version; render it before adopting a take",
                details={"chapter_id": chapter_id},
            )
        project = await fetch_one(
            session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
        )
        # Fork a new version instead of rewriting the current one in place:
        # prose history is append-only and the old text must stay reviewable.
        version = await _clone_chapter_version(
            session,
            project_id,
            chapter_id,
            state_version=int((project or {}).get("state_version") or 0),
            skip_beat_id=beat_id,
            source="rerender",
            reason="adopt_take",
            extra_params={"adopted_run_id": run_id},
        )
        await session.execute(
            text(
                """
                UPDATE beat_render_runs
                SET is_current = TRUE, chapter_version_id = :version
                WHERE project_id = :pid AND chapter_id = :cid AND beat_id = :bid
                  AND id = :rid
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "bid": beat_id,
                "rid": run_id,
                "version": version["id"],
            },
        )
        _, words = await _rebuild_chapter_content(session, project_id, chapter_id)
        # The prose changed, so any existing review no longer describes this
        # text. Send the chapter back to `rendered` and require a fresh review.
        await session.execute(
            text(
                "UPDATE chapters SET status = 'rendered', word_count = :words, "
                "updated_at = now() WHERE project_id = :pid AND id = :cid"
            ),
            {"words": words, "pid": project_id, "cid": chapter_id},
        )
        await touch_project(session, project_id)

    return {
        "status": "adopted",
        "run_id": run_id,
        "beat_id": beat_id,
        "chapter_version_id": str(version["id"]),
        "chapter_version": int(version["version"]),
        "word_count": words,
    }


async def polish_chapter_content(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    new_content: str,
    reason: str = "manual_polish",
) -> dict[str, Any]:
    """Allow author to directly polish prose for unfinalized chapter.

    Creates a new chapter_version (append-only) and runs second-level fact reconcile
    against the active BeatRenderSpecs. Immutable if chapter is finalized.
    """
    clean_content = new_content.strip()
    if not clean_content:
        raise HardValidationFailed("content cannot be empty", details={"chapter_id": chapter_id})

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "finalized chapter is immutable; roll back before editing text",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        if chapter["status"] == "invalidated":
            raise Conflict(
                "chapter was invalidated by rollback; commit a new Delta before editing text",
                details={"chapter_id": chapter_id},
            )

        current = await fetch_one(
            session,
            "SELECT * FROM chapter_versions WHERE project_id = :pid AND chapter_id = :cid AND is_current",
            pid=project_id,
            cid=chapter_id,
        )
        if not current:
            raise NotFound("no current chapter version to polish; render first", details={"chapter_id": chapter_id})

        # Second-level Fact Reconcile (第二层事实对账, FR-REN-05).
        # Facts are objects, and they are checked per Beat: a deleted fact must
        # be rejected with the Beat it belonged to, not silently saved.
        runs = await fetch_all(
            session,
            """
            SELECT r.beat_id, r.content, b.seq AS beat_seq, s.seq AS scene_seq
            FROM beat_render_runs r
            JOIN beats b ON b.id = r.beat_id
            JOIN scenes s ON s.id = b.scene_id
            WHERE r.project_id = :pid AND r.chapter_id = :cid AND r.is_current
            ORDER BY s.seq, b.seq
            """,
            pid=project_id,
            cid=chapter_id,
        )
        specs_by_beat = {
            str(row["beat_id"]): (row.get("spec") or {})
            for row in await fetch_all(
                session,
                """
                SELECT beat_id, spec FROM beat_render_specs
                WHERE project_id = :pid AND chapter_id = :cid AND is_current
                """,
                pid=project_id,
                cid=chapter_id,
            )
        }

        # Match against the whole document, not a paragraph slice: an author may
        # merge/split paragraphs freely, and slicing would then compare a Beat's
        # facts against the wrong text (false rejections). The violation still
        # names the Beat that owned the fact, which is what FR-REN-05 asks for.
        violations: list[dict[str, Any]] = []
        unverifiable: list[dict[str, Any]] = []
        checked_facts = 0
        for run in runs:
            beat_id = str(run["beat_id"])
            body = specs_by_beat.get(beat_id) or {}
            facts = body.get("facts_to_present") or []
            checked_facts += len(facts)
            beat_violations, beat_unverifiable = check_facts(clean_content, facts)
            for item in beat_violations:
                violations.append(
                    {
                        "beat_id": beat_id,
                        "beat_seq": run.get("beat_seq"),
                        "scene_seq": run.get("scene_seq"),
                        **item,
                    }
                )
            for item in beat_unverifiable:
                unverifiable.append({"beat_id": beat_id, **item})

        if violations:
            raise HardValidationFailed(
                "polish would drop planned facts; edit the text without removing them",
                details={
                    "chapter_id": chapter_id,
                    "violations": violations,
                    "unverifiable": unverifiable,
                    "scope": "document",
                },
            )

        facts_check = {
            "total_facts": checked_facts,
            "missing_count": 0,
            "missing_facts": [],
            "unverifiable_count": len(unverifiable),
            "unverifiable": unverifiable[:20],
            "scope": "document",
            "passed": True,
        }

        # Fork new chapter version (append-only, old version preserved)
        max_v = await fetch_one(
            session,
            "SELECT COALESCE(MAX(version), 0) AS v FROM chapter_versions WHERE chapter_id = :cid",
            cid=chapter_id,
        )
        next_v = int(max_v["v"]) + 1

        await session.execute(
            text(
                "UPDATE chapter_versions SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )

        project = await fetch_one(
            session, "SELECT current_plan_version_id FROM projects WHERE id = :pid", pid=project_id
        )

        word_count = count_words(clean_content)
        new_version = await fetch_one(
            session,
            """
            INSERT INTO chapter_versions
                (chapter_id, project_id, version, content, word_count, state_version,
                 beat_map, is_current, render_params, plan_version_id, source)
            VALUES
                (:cid, :pid, :v, :content, :words, :sv, CAST(:beat_map AS JSONB),
                 TRUE, CAST(:params AS JSONB), :plan, 'polish')
            RETURNING *
            """,
            cid=chapter_id,
            pid=project_id,
            v=next_v,
            content=clean_content,
            words=word_count,
            sv=int(current["state_version"]),
            beat_map=json_dumps(current.get("beat_map") or {}),
            params=json_dumps(
                {
                    "source": "manual_edit",
                    "reason": reason,
                    "parent_version": int(current["version"]),
                    "facts_check": facts_check,
                }
            ),
            plan=project.get("current_plan_version_id"),
        )

        await session.execute(
            text(
                "UPDATE chapters SET word_count = :words, updated_at = now() "
                "WHERE project_id = :pid AND id = :cid"
            ),
            {"words": word_count, "pid": project_id, "cid": chapter_id},
        )

        return {
            "chapter_version": new_version,
            "facts_check": facts_check,
        }


async def create_transition_beat(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    scene_id: str | None,
    summary: str,
    seq: int | None = None,
) -> dict[str, Any]:
    """Add an empty-delta transition beat for atmosphere or bridge (PRD guardrail)."""
    clean_summary = summary.strip()
    if not clean_summary:
        raise HardValidationFailed("summary cannot be empty")

    async with transaction(session):
        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict("finalized chapter is immutable", details={"chapter_id": chapter_id})
        if chapter["status"] == "invalidated":
            raise Conflict("chapter was invalidated by rollback", details={"chapter_id": chapter_id})

        actual_scene_id = scene_id
        if not actual_scene_id:
            first_scene = await fetch_one(
                session,
                "SELECT id FROM scenes WHERE project_id = :pid AND chapter_id = :cid ORDER BY seq LIMIT 1",
                pid=project_id,
                cid=chapter_id,
            )
            if not first_scene:
                raise HardValidationFailed("chapter has no scenes to attach transition beat", details={"chapter_id": chapter_id})
            actual_scene_id = str(first_scene["id"])

        if seq is None:
            max_seq = await fetch_one(
                session,
                "SELECT COALESCE(MAX(seq), 0) AS s FROM beats WHERE project_id = :pid AND chapter_id = :cid",
                pid=project_id,
                cid=chapter_id,
            )
            seq = int(max_seq["s"]) + 1

        beat = await fetch_one(
            session,
            """
            INSERT INTO beats
                (project_id, chapter_id, scene_id, seq, beat_type, delta_summary)
            VALUES
                (:pid, :cid, :sid, :seq, 'transition', :summary)
            RETURNING *
            """,
            pid=project_id,
            cid=chapter_id,
            sid=actual_scene_id,
            seq=seq,
            summary=clean_summary,
        )

        await fetch_one(
            session,
            """
            INSERT INTO beat_render_specs
                (project_id, chapter_id, beat_id, spec_version, spec, is_current)
            VALUES
                (:pid, :cid, :bid, 1, CAST(:spec AS JSONB), TRUE)
            RETURNING *
            """,
            pid=project_id,
            cid=chapter_id,
            bid=beat["id"],
            spec=json_dumps(
                transition_spec(
                    summary=clean_summary,
                    beat_id=str(beat["id"]),
                    chapter_id=chapter_id,
                    scene_id=actual_scene_id,
                )
            ),
        )

        return beat

