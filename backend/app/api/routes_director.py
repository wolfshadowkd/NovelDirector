from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import IdempotencyKeyDep, SessionDep, UserDep
from app.schemas.contracts import CustomInput
from app.services import director as director_service
from app.services import projects as project_service
from app.services import working_state as working_state_service
from app.services import chapter_execution as chapter_execution_service
from app.services import render as render_service
from app.schemas.execution_v3 import (
    ActorPreviewRequest,
    ActorPreviewResponse,
    AutopilotRunRequest,
    AutopilotRunResponse,
    ChapterExecutionContextView,
    DirectorOptionV3,
    SelectAndRenderTurnRequest,
)

router = APIRouter(prefix="/api/projects/{project_id}", tags=["director"])

# ===========================================================================
# Legacy Beat Mode Endpoints (V1/V2 - Deprecated in favor of /execution/*)
# 保留用于历史数据读取与底层数据库兼容，前端导演台已全量切换至 Director v3.0
# ===========================================================================


class SelectOptionBody(BaseModel):
    option_id: str
    expected_state_version: int | None = None


class CustomBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    expected_state_version: int | None = None


class CustomCommitBody(BaseModel):
    option_id: str
    expected_state_version: int | None = None


class RegeneratePressureBody(BaseModel):
    """重出本章压力包。`keep_spent=True` 沿用已消耗记录，避免又从第一张牌开始打。"""

    reason: str = ""
    keep_spent: bool = True


class OverrideGateBody(BaseModel):
    """人工放行。reason 是必填的：放行可以，但要留下为什么。"""

    reason: str = Field(min_length=2, max_length=500)


class SelectStrategyBody(BaseModel):
    """选定一组章节策略。`strategy_id` 取自 `strategy_options`。"""

    strategy_id: str = Field(min_length=1, max_length=40)


@router.post("/chapters/{chapter_id}/sessions", status_code=201)
async def create_session(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.create_session(
        session, project_id, chapter_id, str(user["id"])
    )


@router.get("/chapters/{chapter_id}/session")
async def get_active_chapter_session(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    """Restores the unfinished session so leaving the desk is lossless (§15.5)."""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.get_active_session(session, project_id, chapter_id)


@router.get("/sessions/{session_id}")
async def get_session(
    project_id: str, session_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.get_session_detail(session, project_id, session_id)


@router.get("/sessions/{session_id}/filtered")
async def list_filtered_options(
    project_id: str, session_id: str, session: SessionDep, user: UserDep
) -> list[dict]:
    """被硬过滤掉的选项（PRD 15.6「已过滤 N 项」抽屉）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.list_filtered_options(session, project_id, session_id)


@router.post("/sessions/{session_id}/options")
async def generate_options(
    project_id: str,
    session_id: str,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    """返回 `{options, filtered_count, state_version, round_no, turn_id}`。

    以前返回裸数组，前端只能拿父组件 prop 猜 `state_version` 做乐观锁基准，
    提交后几乎必然误报 stale（评审 P0-3）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.generate_options(
        session, project_id, session_id, str(user["id"]), idem
    )


@router.post("/sessions/{session_id}/reroll")
async def reroll_options(
    project_id: str,
    session_id: str,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.reroll_options(
        session, project_id, session_id, str(user["id"]), idem
    )


@router.post("/sessions/{session_id}/select")
async def select_option(
    project_id: str,
    session_id: str,
    payload: SelectOptionBody,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await director_service.select_option(
        session,
        project_id,
        session_id,
        payload.option_id,
        str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return result.model_dump(mode="json")


@router.post("/sessions/{session_id}/custom/draft")
async def draft_custom_input(
    project_id: str,
    session_id: str,
    payload: CustomBody,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """自定义推进第一步：抽取 + 硬校验 + 人话摘要，不落状态（FR-DIR-05）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.draft_custom_input(
        session,
        project_id,
        session_id,
        CustomInput(text=payload.text),
        str(user["id"]),
    )


@router.post("/sessions/{session_id}/custom/commit")
async def commit_custom_input(
    project_id: str,
    session_id: str,
    payload: CustomCommitBody,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    """自定义推进第二步：确认草案并落库。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await director_service.commit_custom_option(
        session,
        project_id,
        session_id,
        payload.option_id,
        str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return {
        "option": result["option"],
        "commit": result["commit"].model_dump(mode="json"),
    }


@router.post("/sessions/{session_id}/custom")
async def custom_input(
    project_id: str,
    session_id: str,
    payload: CustomBody,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    """一步式自定义推进（抽取 → 校验 → 落库）。界面走 draft/commit 两步。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await director_service.custom_input(
        session,
        project_id,
        session_id,
        CustomInput(text=payload.text),
        str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return {
        "option": result["option"],
        "commit": result["commit"].model_dump(mode="json"),
    }


@router.post("/options/{option_id}/preview")
async def preview_option(
    project_id: str, option_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.preview_option(
        session, project_id, option_id, str(user["id"])
    )


@router.post("/sessions/{session_id}/conclude")
async def conclude_session(
    project_id: str, session_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.conclude_session(
        session, project_id, session_id, str(user["id"])
    )


class FinalizeChapterBody(BaseModel):
    prose: str | None = None
    note: str | None = None


@router.get("/chapters/{chapter_id}/working-state")
async def get_chapter_working_state(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await working_state_service.get_working_state_overview(
        session, project_id, chapter_id
    )


@router.post("/chapters/{chapter_id}/finalize-atomic")
async def finalize_chapter_atomic(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    payload: FinalizeChapterBody | None = None,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    results = await working_state_service.finalize_chapter_atomic(
        session, project_id, chapter_id, str(user["id"])
    )
    return {
        "finalized": True,
        "chapter_id": chapter_id,
        "committed_deltas": [
            r.model_dump(mode="json") if hasattr(r, "model_dump") else r
            for r in results
        ],
    }


# ===========================================================================
# Execution Tier v3.0 Endpoints
# ===========================================================================


@router.post("/chapters/{chapter_id}/execution/strategy/options")
async def generate_strategy_options(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    force: bool = False,
) -> list[dict]:
    """生成 3 组章节策略（本章目标 / 核心冲突 / 锚点 / 场景功能位 / 钩子指向）。

    这是**策略层**，不含任何情节。作者选定一组之后，场景选项才会生成——
    否则三个方案会先于"这一章要论证什么"出现，只能靠局部爽感取胜。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.generate_chapter_strategy_options(
        session, project_id, chapter_id, user_id=str(user["id"]), force=force
    )


@router.post("/chapters/{chapter_id}/execution/strategy/select")
async def select_strategy(
    project_id: str,
    chapter_id: str,
    payload: SelectStrategyBody,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """选定策略：重建锚点窗口、按策略预算重排场景，并生成第一批场景选项。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.select_chapter_strategy(
        session,
        project_id,
        chapter_id,
        payload.strategy_id,
        user_id=str(user["id"]),
    )


@router.post("/execution/open")
async def open_next_chapter(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """打开「下一条要写的章」，没有就现场排一张局面卡再建章。

    建书只入库、不预排章节：作者点进导演台时才知道要写第一章。
    这条入口就是那个「点进去」的动作——它保证这次一定有一个可以写的章，
    否则导演台会停在一个「还没有章节」的空屏上。

    返回 `{chapter_id, chapter_no, created, source, title?, error?}`；
    `chapter_id` 为空表示没排出来，`error` 说明原因（不静默）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    from app.services.next_chapter import ensure_next_chapter

    return await ensure_next_chapter(session, project_id, user_id=str(user["id"]))


@router.get("/chapters/{chapter_id}/execution/context")
async def get_execution_context(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """获取章节当前执行上下文视界（引力坐标、当前回合、待达路标、正文留痕等）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.get_or_create_execution_context(
        session, project_id, chapter_id, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/execution/options")
async def generate_turn_options(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    force_regenerate: bool = False,
) -> list[DirectorOptionV3]:
    """为当前回合生成/刷新 3 个差异化场景推进方案。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.generate_director_turn_options(
        session, project_id, chapter_id, user_id=str(user["id"]), force_regenerate=force_regenerate
    )


@router.post("/chapters/{chapter_id}/plan/regenerate")
async def regenerate_chapter_plan(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """重新生成这一章的规划（单元剧情弧 + 局面卡）。

    顺序是硬的：先判这一章涉及的 Bible 模块有没有扩写完，没写完先补扩写，再排卡。
    已写过正文的章不许重排（正文与局面卡会对不上），原因随响应返回。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    from app.services.chapter_plan import regenerate_chapter_plan as _regenerate

    return await _regenerate(session, project_id, chapter_id, user_id=str(user["id"]))


@router.post("/chapters/{chapter_id}/cast/prepare")
async def prepare_chapter_cast(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """补齐本章上场实体的演出卡（外貌 / 口吻 / 地点感官 / 道具外观）。

    导演台上那条「演出卡还缺」原来是死信：它让作者去另一个页面手填。现在可以就地
    补——一次调用补完，返回谁补了哪几个字段。失败不阻断：正文照写，缺口提示还在。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.prepare_chapter_cast(
        session, project_id, chapter_id, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/pressure/regenerate")
async def regenerate_chapter_pressure(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    payload: RegeneratePressureBody | None = None,
) -> dict:
    """重出本章压力包（P0-2）。

    `PressureExhausted` 说明本章的牌打完了、升级阶梯也用完了。这不是模型故障，
    是可观测的工程事件：该换一批牌，而不是让 Director 硬编或重复上一张。
    只重出这一章，不动同 arc 的其他章——否则一次耗尽会连带作废 5 章。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    body = payload or RegeneratePressureBody()
    return await chapter_execution_service.regenerate_chapter_pressure(
        session,
        project_id,
        chapter_id,
        reason=body.reason,
        keep_spent=body.keep_spent,
        user_id=str(user["id"]),
    )


@router.post("/chapters/{chapter_id}/execution/actor-preview")
async def actor_preview_option(
    project_id: str,
    chapter_id: str,
    payload: ActorPreviewRequest,
    session: SessionDep,
    user: UserDep,
) -> ActorPreviewResponse:
    """按需调用 Actor v2.0 对选定方案执行微试演（80~150字交锋台词）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.preview_actor_turn(
        session, project_id, chapter_id, payload.option_id, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/execution/select-and-render")
async def select_and_render_turn(
    project_id: str,
    chapter_id: str,
    payload: SelectAndRenderTurnRequest,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """确认选择方案：状态引擎确定性执行 StateDelta，Narrator 一次性渲染 600~1000 字场景。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.execute_turn_select_and_render(
        session,
        project_id,
        chapter_id,
        option_id=payload.option_id,
        custom_option=payload.custom_option,
        user_id=str(user["id"]),
    )


@router.post("/chapters/{chapter_id}/execution/finalize-gate")
async def finalize_chapter_gate(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    max_edits: int = 1,
) -> ChapterExecutionContextView:
    """触发 Reviewer v2.0 终审与 ChapterEditor 定向精修闭环交付。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.finalize_chapter_quality_gate(
        session, project_id, chapter_id, user_id=str(user["id"]), max_edits=max_edits
    )


@router.post("/chapters/{chapter_id}/execution/edit")
async def propose_chapter_edit(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """统一编辑器的「AI 精修」：风格审计 → 按问题单精修 → 返回建议稿。

    与 `/execution/refine` 的区别：那条会立刻复检并落库；这条只返回建议稿
    （`edit_proposal`），作者对比、微调后自己点保存（走 `/polish` 的事实对账）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.propose_style_edit_for_chapter(
        session, project_id, chapter_id, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/execution/refine")
async def refine_chapter_with_ai(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """AI 一键精修：对当前**所有**未过项做一次全文精修，然后自动复检。

    与 `finalize-gate` 的区别：不看 route。作者点这个按钮的语义是"先让 AI 把
    问题都在正文里补掉"，结构层的缺口也尝试补写，补不出来再回上游。
    返回精修后的完整上下文（`full_prose` 即精修全文，`refine_result` 是本轮报告）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.refine_chapter_with_ai(
        session, project_id, chapter_id, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/execution/override-gate")
async def override_chapter_gate(
    project_id: str,
    chapter_id: str,
    payload: OverrideGateBody,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """人工放行未过闸的章节。

    没有这个入口，`needs_human` 就是死胡同。放行会写进
    `chapters.gate_detail.override = {by, at, reason}`，并把该版本置为
    `is_current=true`、`gate_status='overridden'`。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.override_chapter_gate(
        session, project_id, chapter_id, reason=payload.reason, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/execution/rerender")
async def rerender_chapter_prose(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """重出正文层（route=narrator）：保留场景 beat 清单，丢掉现有正文重写一遍。

    闸门 409 的文案一直写着"可重出该层"，`route()` 也一直算得出 `narrator`，
    但 API 上没有这个出口——于是 C1_hook / C6_repeat / C11_style 这类"beat 是好的、
    正文没写好"的失败，作者只能选「人工放行」，把质量反馈直接扔掉。

    与 `refine` 的区别：refine 在现有正文上改；这个是从 beat 重新写。
    与 `finalize-gate` 的区别：那个不接受旧正文，直接判；这个先重写再判。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.rerender_chapter_prose(
        session, project_id, chapter_id, user_id=str(user["id"])
    )


class RenderFromScenesRequest(BaseModel):
    """V3 章节的整章成稿：可选覆盖目标字数，不传就用本章字数规划。"""

    target_word_count: int | None = None


@router.post("/chapters/{chapter_id}/execution/render-from-scenes")
async def render_chapter_from_turn_scenes(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    payload: RenderFromScenesRequest | None = None,
) -> dict:
    """把导演台推演出的场景摘要一次渲染成整章正文，并写进正文版本。

    「正文与校审」页的渲染按钮走的是旧的 beat 链路（`render.py`），它要求章节
    在 `beats` 表里有行；V3 的章节只有导演台的场景摘要，于是那一页永远回
    「chapter has no Beats to render」。这里补齐 V3 的出口：产物与那一页读的是
    同一个 `chapter_versions` 当前版本，作者写到一半可以直接去校审。

    返回 `{chapter_version_id, word_count, beats_total}`。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.render_chapter_prose_from_scenes(
        session,
        project_id,
        chapter_id,
        user_id=str(user["id"]),
        target_word_count=(payload.target_word_count if payload else None),
    )


@router.get("/chapters/{chapter_id}/execution/render-from-scenes/{job_id}")
async def get_scene_render_job(
    project_id: str,
    chapter_id: str,
    job_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """轮询整章成稿任务：状态、进度、失败原因、产出的正文版本。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.render_job_status(session, project_id, chapter_id, job_id)


@router.post("/chapters/{chapter_id}/execution/commit-rollover")
async def commit_chapter_state_and_rollover(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> ChapterExecutionContextView:
    """终稿状态对账与跨章提交结算（ChapterStateCommitter）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.reconcile_and_commit_chapter(
        session, project_id, chapter_id, user_id=str(user["id"])
    )


@router.post("/chapters/{chapter_id}/execution/autopilot")
async def run_autopilot(
    project_id: str,
    chapter_id: str,
    payload: AutopilotRunRequest,
    session: SessionDep,
    user: UserDep,
) -> AutopilotRunResponse:
    """自动巡航模式：自动选优推进完全部回合，并完成终审与精修交付。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await chapter_execution_service.run_autopilot_chapter(
        session, project_id, chapter_id, user_id=str(user["id"]), max_edits=payload.max_edits
    )

