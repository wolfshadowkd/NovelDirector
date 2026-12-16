from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from app.api.deps import IdempotencyKeyDep, SessionDep, UserDep
from app.core.config import settings
from app.core.errors import Conflict, HardValidationFailed
from app.core.schema_repair import align_dict_to_schema
from app.db.session import fetch_all, fetch_one
from app.schemas.architecture import ArchitectureGenerateResponse, ArchitectureView
from app.schemas.contract_document import ContractCompileResponse, ContractDocumentView
from app.schemas.contracts import (
    ArchitectureConfirmRequest,
    ArchitectureGenerateRequest,
    CommitRequest,
    ContractCompileRequest,
    GenesisConfirmRequest,
    GenesisGenerateRequest,
    IntentUpdate,
    NextVolumeRequest,
    OpeningOptionsRequest,
    OpeningPackRequest,
    ProjectUpdate,
    PurgeAllArchivedRequest,
    PurgeProjectRequest,
    SetupProtagonistRequest,
    SetupStateUpdate,
)
from app.schemas.genesis import GenesisGenerateResponse, GenesisProblem, GenesisView
from app.services import bible_sync as bible_sync_service
from app.services import runtime_state as runtime_state_service
from app.services import volume_state as volume_state_service
from app.schemas.opening_conditions import (
    OpeningConditionsView,
    OpeningProposalResponse,
)
from app.services import architecture as architecture_service
from app.services import contract_constitution, craft
from app.services.arch_v2 import contract_constitution as arch_contract_constitution
from app.services.arch_v2 import onboarding as arch_onboarding
from app.services import contract_document as contract_document_service
from app.services import genesis as genesis_service
from app.services import kernel as kernel_service
from app.services import onboarding as onboarding_service
from app.services import opening_conditions as opening_service
from app.services import planning as planning_service
from app.services import projects as project_service
from app.services import runtime as runtime_service
from app.services.quality import GateReport, check_bible_blueprint_report, check_bible_report
from app.services.state.service import commit_delta

router = APIRouter(prefix="/api", tags=["projects"])


async def _resolve_bible_lifecycle(
    session: AsyncSession, project_id: str, bible: Any
) -> str | None:
    """这份 Bible 处在哪一阶段：骨架（blueprint_ready）还是完整（expanded/confirmed）。

    不能只看 payload。客户端传来的是一份 `NovelBibleV2`，它**没有**
    `lifecycle_status` 字段；草稿写入还会显式把这个键剥掉
    （`reset_working_draft`），所以 payload 里永远是 None。于是骨架文档被当成
    完整圣经校验，Genesis 被 hard_rules / must_hide_until_reveal /
    physical_appearance 这些**扩写期字段**挡在第 4 步——而这些字段 Genesis
    根本不消费。

    以库里工作版本为准；库里没有（测试/手工传文档）才回落到 payload。
    """
    if isinstance(bible, dict):
        raw = bible.get("lifecycle_status")
        if raw:
            return str(raw)
    from app.services import bible_store

    aggregate = await bible_store.get_working_bible(session, project_id)
    return aggregate.lifecycle_status if aggregate is not None else None


def _looks_like_bible(value: Any) -> bool:
    """判断拿到的到底是不是一份 Bible。

    没有 Bible 时 Genesis 本来就只能凭空造初始状态（测试与"跳过设定"路径），
    那不是闸门要管的事——闸门管的是"有 Bible 但它是空的"。
    """
    if not isinstance(value, dict) or not value:
        return False
    world = value.get("world") or {}
    if isinstance(world, dict) and (world.get("background") or world.get("setting")):
        return True
    return any(value.get(k) for k in ("characters", "power_systems", "mystery_registry", "locations"))



@router.get("/genres")
async def list_genres(session: SessionDep) -> list[dict]:
    return await fetch_all(
        session,
        "SELECT code, name, dimension, plugin_key, enabled_mvp, sort_order "
        "FROM genres ORDER BY dimension, sort_order",
    )


@router.get("/platforms")
async def list_platforms(session: SessionDep) -> list[dict]:
    return await fetch_all(
        session,
        "SELECT id, name, version, chapter_word_min, chapter_word_max, "
        "hook_min_score, review_pass_score FROM platform_profiles ORDER BY id",
    )


@router.post("/projects", status_code=201)
async def create_project(
    payload: project_service.ProjectCreate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    return await project_service.create_project(session, str(user["id"]), payload)


@router.get("/projects")
async def list_projects(
    session: SessionDep,
    user: UserDep,
    status: str | None = Query(default=None),
    genre: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    sort: str = Query(default="updated"),
    include_archived: bool = Query(default=False),
) -> list[dict]:
    """Bookshelf listing (PRD v1.3 §15.4): filters, sort, derived card fields."""
    return await project_service.list_shelf(
        session,
        str(user["id"]),
        status=status,
        genre=genre,
        q=q,
        sort=sort,
        include_archived=include_archived,
    )


@router.get("/projects/{project_id}")
async def get_project(project_id: str, session: SessionDep, user: UserDep) -> dict:
    project = await project_service.get_project(session, project_id, str(user["id"]))
    counts = await fetch_one(
        session,
        """
        SELECT
          (SELECT count(*) FROM chapters WHERE project_id = :pid) AS chapters,
          (SELECT count(*) FROM state_deltas WHERE project_id = :pid AND status = 'committed') AS deltas,
          (SELECT count(*) FROM state_snapshots WHERE project_id = :pid) AS snapshots,
          (SELECT count(*) FROM chapter_versions WHERE project_id = :pid) AS versions
        """,
        pid=project_id,
    )
    return {"project": project, "counts": counts}


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: str,
    payload: ProjectUpdate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """Rename and/or walk the status matrix (§15.4 卡片菜单)."""
    uid = str(user["id"])
    # Rename first: once archived the row is no longer editable, so a combined
    # "rename + archive" request must apply the title while it still can.
    row = None
    if payload.title:
        row = await project_service.rename_project(session, project_id, uid, payload.title)
    if payload.status:
        row = await project_service.set_project_status(session, project_id, uid, payload.status)
    return row or await project_service.get_shelf_row(session, project_id, uid)


@router.post("/projects/{project_id}/restore")
async def restore_project(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """Un-archive (§15.4 从归档恢复)."""
    return await project_service.restore_project(session, project_id, str(user["id"]))


@router.post("/projects/archived/purge-all")
async def purge_all_archived_projects(
    payload: PurgeAllArchivedRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """一键彻底清除所有**已归档**的小说：章节、状态、正文版本一并消失。

    作者必须手动输入「确认删除全部书籍」放行。
    """
    return await project_service.purge_all_archived_projects(
        session, str(user["id"]), payload.confirm_text
    )


@router.post("/projects/{project_id}/purge")
async def purge_project(
    project_id: str,
    payload: PurgeProjectRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """彻底删除一本**已归档**的小说：章节、状态、正文版本一并消失。

    用 POST 而不是 DELETE：需要携带 `confirm_title` 让作者把书名打一遍，
    而带 body 的 DELETE 在各层代理里支持得并不一致。
    """
    return await project_service.purge_project(
        session, project_id, str(user["id"]), payload.confirm_title
    )


@router.get("/projects/{project_id}/resume")
async def resume_project(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """Where "继续写作" lands: wizard step for drafts, chapter+session otherwise."""
    return await project_service.resume_target(session, project_id, str(user["id"]))


@router.put("/projects/{project_id}/setup")
async def save_setup_state(
    project_id: str,
    payload: SetupStateUpdate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """Persist wizard progress so the draft can be resumed (§15.3)."""
    return await project_service.save_setup_state(
        session,
        project_id,
        str(user["id"]),
        step=payload.step,
        total_steps=payload.total_steps,
        drafts=payload.drafts,
        title=payload.title,
    )


@router.post("/projects/{project_id}/setup/protagonist", status_code=201)
async def setup_protagonist(
    project_id: str,
    payload: SetupProtagonistRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """第 1 步的产物：主角最小人物行先落库（设计文档 §4.1）。

    内核的 `protagonist_id` 是必填 UUID，所以必须在定内核之前就有一行可指。
    这里只写姓名与一句话定位，第 3 步建圣经时再补全。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await onboarding_service.upsert_protagonist(
        session,
        project_id,
        name=payload.name,
        positioning=payload.positioning,
    )


@router.post("/projects/{project_id}/genesis", status_code=201)
async def generate_genesis(
    project_id: str, session: SessionDep, user: UserDep
) -> dict:
    """第 6 步：生成并冻结 Genesis（设计文档 §4.1 / §9）。

    幂等：已经冻结过就直接返回那一份。Genesis 是 L0 资产，「再生成」只会
    让开局的证据变成两个版本。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await runtime_service.ensure_genesis(
        session, project_id, user_id=str(user["id"])
    )


@router.delete("/projects/{project_id}", status_code=204)
async def archive_project(project_id: str, session: SessionDep, user: UserDep) -> None:
    await project_service.delete_project(session, project_id, str(user["id"]))


@router.get("/projects/{project_id}/bible")
async def get_bible(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.get_bible(session, project_id)


@router.get("/projects/{project_id}/plan")
async def get_plan(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.get_plan(session, project_id)


@router.get("/projects/{project_id}/volumes")
async def list_volumes(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """卷的运行时事实 + 全书阶梯。

    `volumes` 是已经物化的卷（含开卷 / 封卷章号，都是事后事实）；
    `ladder` 是还没抬上来的台阶（设计）。两者分开，作者才能回答
    「现在第几卷、后面还有几阶」。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    volumes = await volume_state_service.list_volumes(session, project_id)
    ladder = await volume_state_service.load_ladder(session, project_id)
    active = next((v for v in volumes if v.get("status") == "active"), None)
    return {
        "active_volume": active,
        "volumes": volumes,
        "ladder": ladder,
        "remaining_tiers": max(0, len(ladder) - len(volumes)),
    }


class VolumeCloseRequest(BaseModel):
    """提前封卷：毕业条件已经满足、但作者想立刻收尾时用。"""

    summary: str = ""


@router.post("/projects/{project_id}/volumes/close")
async def close_current_volume(
    project_id: str,
    payload: VolumeCloseRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """作者手动封卷。

    自动封卷只在「毕业条件满足 + 章数到了预算下限」时发生。写得比预算短、
    但作者认为这一卷该收了的场合，走这个入口——卷的起止章号仍然在这一刻
    才成为事实。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    active = await volume_state_service.active_volume(session, project_id)
    if not active:
        raise Conflict(
            "当前没有正在写的卷，无法封卷", details={"project_id": project_id}
        )
    last = await fetch_one(
        session,
        "SELECT COALESCE(MAX(chapter_no), 0) AS n FROM chapters WHERE project_id = :pid",
        pid=project_id,
    )
    chapter_no = int((last or {}).get("n") or 0)
    result = await volume_state_service.close_volume(
        session,
        project_id,
        chapter_no=chapter_no,
        summary=payload.summary,
        evidence="作者手动封卷",
        next_chapter_no=chapter_no + 1,
    )
    # 封卷与抬阶要一起落库：只封了卷却没抬下一阶，下一章就没有可挂的父级。
    await session.commit()
    return {
        "closed": result.get("closed"),
        "next_volume": result.get("next"),
    }


@router.post("/projects/{project_id}/plan/volumes")
async def plan_next_volume(
    project_id: str,
    payload: NextVolumeRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """滚动开卷：本卷写完后追加下一卷（章节 + 场 + 拍）。

    产品最大的承载问题是「写完一卷就没有下一卷」——规划只在 onboarding 建过一次。
    这里是受控的追加入口：上一卷未定稿时 409，`force=true` 是显式越权。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await planning_service.plan_next_volume(
        session, project_id, str(user["id"]), payload
    )


@router.get("/craft/taxonomy")
async def get_craft_taxonomy() -> dict:
    """钩子 / 爽点 / 拍子类型字典：前端与提示词共用同一套词。"""
    return {
        "hooks": craft.hook_catalog(),
        "payoffs": craft.payoff_catalog(),
        "beats": [
            {"code": code, "label": row["label"], "guidance": row["guidance"]}
            for code, row in craft.BEAT_TYPES.items()
        ],
    }


@router.get("/projects/{project_id}/intent")
async def get_intent(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """FR-DIR-13：全书作者意图 + 当前焦点。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.get_intent(session, project_id)


@router.patch("/projects/{project_id}/intent")
async def update_intent(
    project_id: str, payload: IntentUpdate, session: SessionDep, user: UserDep
) -> dict:
    """保存即生效，不走圣经/规划升版。"""
    return await project_service.update_intent(
        session,
        project_id,
        str(user["id"]),
        payload.author_intent,
        payload.current_focus,
    )


@router.get("/projects/{project_id}/chapters")
async def list_chapters(project_id: str, session: SessionDep, user: UserDep) -> list[dict]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.list_chapters(session, project_id)


@router.post("/projects/{project_id}/deltas")
async def commit_manual_delta(
    project_id: str,
    payload: CommitRequest,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await commit_delta(
        session,
        project_id,
        payload.draft,
        user_id=str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
        event_kind=payload.event_kind,
        correction_of=str(payload.correction_of) if payload.correction_of else None,
    )
    return result.model_dump(mode="json")


# ---------------------------------------------------------------------------
# P1: 剧情弧 (Narrative Arcs) 与滚动大纲 (Rolling Plan)
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/arcs")
async def create_narrative_arc(
    project_id: str,
    payload: dict,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """创建跨章节剧情弧。"""
    from app.services import narrative_arcs

    await project_service.get_project(session, project_id, str(user["id"]))
    return await narrative_arcs.create_arc(
        session,
        project_id,
        name=payload.get("name") or "新剧情线",
        arc_type=payload.get("arc_type") or "main_plot",
        volume_no=int(payload.get("volume_no") or 1),
        core_promise=payload.get("core_promise") or "",
        milestones=payload.get("milestones"),
        target_chapters=payload.get("target_chapters"),
    )


@router.get("/projects/{project_id}/arcs")
async def list_narrative_arcs(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    volume_no: int | None = Query(None),
    status: str | None = Query(None),
) -> list[dict]:
    """查询剧情弧列表。"""
    from app.services import narrative_arcs

    await project_service.get_project(session, project_id, str(user["id"]))
    return await narrative_arcs.list_arcs(
        session, project_id, volume_no=volume_no, status=status
    )


@router.get("/projects/{project_id}/rolling-plan")
async def get_project_rolling_plan(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    current_chapter_no: int = Query(1),
    horizon: int = Query(3),
) -> dict:
    """获取当前滚动大纲（近端精细规划 + 远端骨架）。"""
    from app.services import rolling_plan

    await project_service.get_project(session, project_id, str(user["id"]))
    return await rolling_plan.get_rolling_plan(
        session, project_id, current_chapter_no=current_chapter_no, horizon=horizon
    )


@router.post("/projects/{project_id}/rolling-plan/replan")
async def replan_project_horizon(
    project_id: str,
    payload: dict,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """未来未定稿章节滚动重算。"""
    from app.services import rolling_plan

    await project_service.get_project(session, project_id, str(user["id"]))
    return await rolling_plan.replan_horizon(
        session,
        project_id,
        from_chapter_no=int(payload.get("from_chapter_no") or 1),
        horizon=int(payload.get("horizon") or 3),
        chapter_updates=payload.get("chapter_updates"),
    )


@router.post(
    "/projects/{project_id}/contract/baseline",
    response_model=ContractCompileResponse,
)
async def compile_baseline_contract(
    project_id: str,
    payload: ContractCompileRequest,
    session: SessionDep,
    user: UserDep,
) -> ContractCompileResponse:
    """第 4 步：把 Kernel + Bible 编译成 Baseline Contract v0（Stage 4 方案）。

    返回 `{contract, source, problems}`，**不落库**：编译产物是作者要审阅、
    要逐条确认的草案。确认发生在建书时（`/onboarding/complete` 带上
    `contract`），这样「作者看到的」和「写进书里的」永远是同一份。

    刻意不接受 Plan：这一阶段只编译基础约束。依赖卷/章/Arc/伏笔位置的
    结构性约束属于 Contract v1，走 `/contract/compiled-v1`。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    if payload.kernel:
        kernel = payload.kernel
    else:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current["confirmed"] or current["kernel"]

    result = await contract_constitution.compile_kernel_to_contract(
        kernel=kernel,
        bible=payload.bible,
        confirmed_decisions=payload.confirmed_decisions,
        session=session,
        user_id=str(user["id"]),
    )
    # 用模型再收一次：`normalize_contract` 负责把近似输出收成合法值，
    # 这里负责「收完之后必须长成这样」，坏字段过不了这一关。
    return ContractCompileResponse.model_validate(result)


@router.get(
    "/projects/{project_id}/contract/document",
    response_model=ContractDocumentView,
)
async def get_contract_document(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> ContractDocumentView:
    """读这本书确认过的契约文档（作者视角的那一份）。

    立项期返回 `document=null, version=0`：契约还在草稿里，建书才落库。
    `document=null` 而 `version>0` 说明是老项目——那时还没有这一列。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await contract_document_service.get_contract_document(session, project_id)


@router.post(
    "/projects/{project_id}/contract/document/repair-guard",
    response_model=ContractDocumentView,
)
async def repair_contract_style_guard(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> ContractDocumentView:
    """给旧契约补上缺失的文风护栏。

    2026-12-15 之前编译的契约整块没有 `style_and_tone_guard`。这里只从已确认
    内核的叙事基调派生并写入这一块，不改任何一条规则；幂等，已齐备时原样返回。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    view = await contract_document_service.repair_style_guard(session, project_id)
    await session.commit()
    return view


@router.post(
    "/projects/{project_id}/opening/options",
    response_model=OpeningProposalResponse,
)
async def propose_opening_options(
    project_id: str,
    payload: OpeningOptionsRequest,
    session: SessionDep,
    user: UserDep,
) -> OpeningProposalResponse:
    """给出 3 个平行的 t=0 开局候选（或把作者手写的开局实例化成 1 张卡）。

    **不落库**：候选是作者要挑的草案。选定之后走 `/opening/pack` 一次生成
    Bible 骨架 + Genesis。

    这一步发生在 Bible 之前——所以只吃内核，不吃 Bible：此刻还没有角色名与
    地点名，正是要靠开局卡把它们定下来。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await opening_service.propose_opening_options(
        session,
        project_id,
        kernel=payload.kernel,
        user_preference=payload.preferences,
        avoid=payload.avoid,
        opening_style=payload.opening_style,
        manual_opening=payload.manual_opening,
        user_id=str(user["id"]),
    )
    return OpeningProposalResponse.model_validate(result)


@router.post("/projects/{project_id}/opening/pack")
async def build_opening_pack(
    project_id: str,
    payload: OpeningPackRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """选定开局卡后，一次生成开局包：最小 Bible 骨架 + Genesis。

    对作者是一个动作；对工程也是**一次**模型调用（同一份 JSON 里先写 bible、
    再写 genesis）。落库仍然分开：Bible → `bibles` / `bible_*`；
    Genesis → `projects.genesis`；选中的卡 → `projects.opening_conditions`。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await arch_onboarding.build_opening_pack(
        session,
        project_id,
        user_id=str(user["id"]),
        option=payload.option,
        manual_opening=payload.manual_opening,
        kernel=payload.kernel,
        opening_style=payload.opening_style,
        variation_axis=payload.variation_axis,
        force=payload.force,
    )
    return result


@router.get(
    "/projects/{project_id}/opening",
    response_model=OpeningConditionsView,
)
async def get_opening(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> OpeningConditionsView:
    """读这本书已选定的开局卡。立项期返回空视图。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await opening_service.get_opening_conditions(session, project_id)


@router.post(
    "/projects/{project_id}/genesis/generate",
    response_model=GenesisGenerateResponse,
)
async def generate_genesis_draft(
    project_id: str,
    payload: GenesisGenerateRequest,
    session: SessionDep,
    user: UserDep,
) -> GenesisGenerateResponse:
    """单独重新生成 Genesis（不落库）。

    正常流程里 Genesis 由 `/opening/pack` 一次性生成；这个接口给「改过 Bible，
    想重推初始状态」用。开局卡是唯一事实来源，缺了它就只能凭空造一个「现在」。
    """
    await project_service.get_project(session, project_id, str(user["id"]))

    opening = payload.opening_conditions
    if not opening:
        opening = await opening_service.get_raw_opening_conditions(session, project_id)
    card = opening_service.resolve_opening_option(opening) if opening else {}
    if not card:
        raise HardValidationFailed(
            "还没有选定的开局卡：Genesis 必须照着 t=0 开局生成，"
            "先在第 3 步选一个开局。",
            details={"project_id": project_id, "missing": "opening_conditions"},
        )

    if payload.kernel:
        kernel = payload.kernel
    else:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current["confirmed"] or current["kernel"]

    if payload.bible:
        bible = payload.bible
    else:
        stored = await project_service.get_bible(session, project_id)
        bible = (stored or {}).get("bible") or stored

    # v4.0 fail-closed：Bible 没闭合就不许进 Genesis。
    # Genesis 是 L0 基准，它按 Bible 的事实表推初始状态；Bible 里 location/faction/
    # 道具外观是空的，Genesis 只能留空，正文再靠模型现编——日志里那只"末世里的
    # 科幻应急灯"就是这么长出来的。缺陷必须拦在这里，不能让它渗到正典。
    #
    # v4.0.1：只有 blocking 才拦。reveal_plan / decision_deadline_chapter 这类
    # "揭示节奏"字段 Genesis 不消费，用它们拦这一步等于让作者拿着已经写完的
    # Bible 卡死在这里；改成 advisory，照常随结果返回。
    bible_warnings: list[str] = []
    if settings.bible_gate_enforce and not payload.force:
        if _looks_like_bible(bible):
            # 阶段判定以库里工作版本为准，见 `_resolve_bible_lifecycle`：
            # payload 里的 `NovelBibleV2` 天生没有这个字段。
            lifecycle = await _resolve_bible_lifecycle(session, project_id, bible)
            # 新流程：仅骨架阶段 (blueprint_ready) 使用骨架级闭环校验；
            # 已扩写/已确认或内联完整圣经走全量校验。
            if lifecycle == "blueprint_ready":
                report = check_bible_blueprint_report(bible, kernel)
            else:
                report = check_bible_report(bible, kernel)
        else:
            report = GateReport()
        bible_warnings = report.advisory
        if report.blocking:
            raise HardValidationFailed(
                "Bible 还没闭合，先补全设定再生成初始状态（以下字段为空，正文只能现编）：\n- "
                + "\n- ".join(report.blocking[:10]),
                details={
                    "label": "Novel Bible",
                    "gate": "bible_closure",
                    "problems": report.blocking,
                    "advisory": report.advisory,
                },
            )

    result = await genesis_service.compile_genesis(
        kernel=kernel,
        bible=bible,
        opening_shot=card,
        project_id=project_id,
        session=session,
        user_id=str(user["id"]),
    )
    if bible_warnings:
        # 不拦，但必须让作者看见：这几条会在排布伏笔时变成麻烦。
        merged = list(result.get("problems") or [])
        merged.extend(
            GenesisProblem(field="Novel Bible", issue=f"（不影响本步）{w}")
            for w in bible_warnings
        )
        result = {**result, "problems": merged}
    return GenesisGenerateResponse.model_validate(result)


@router.post("/projects/{project_id}/genesis/confirm", response_model=GenesisView)
async def confirm_genesis_document(
    project_id: str,
    payload: GenesisConfirmRequest,
    session: SessionDep,
    user: UserDep,
) -> GenesisView:
    """作者确认 Genesis：草案 → 已确认，并落库。

    确认之后禁止覆盖。要改初始状态只能重新生成开局包。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    opening = payload.opening_conditions
    if not opening:
        stored = await opening_service.get_raw_opening_conditions(session, project_id)
        opening = stored
    result = await genesis_service.confirm_genesis(
        session, project_id, document=payload.document
    )
    return genesis_service.build_view(result["document"], opening)


@router.get("/projects/{project_id}/genesis", response_model=GenesisView)
async def get_genesis_view(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> GenesisView:
    """读这本书的 Genesis。立项期返回 `document=null`。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    document = await genesis_service.get_genesis(session, project_id)
    opening = await opening_service.get_raw_opening_conditions(session, project_id)
    return genesis_service.build_view(document, opening)





async def _resolve_architecture_inputs(
    session: AsyncSession,
    project_id: str,
    *,
    kernel: dict | None,
    bible: dict | None,
    contract: dict | None,
    opening: dict | None,
    genesis: dict | None,
) -> tuple[dict | None, dict | None, dict | None, dict | None, dict | None]:
    """把五份输入凑齐：payload 优先，缺的从库里取。

    Bible 从 v3 实体表投影成旧形状（`bible_store.load_document`），拿不到就
    留空——人物校验在没有 Bible 时会退化成「只认 Opening Conditions 的
    character_id」，不会凭空报「无效人物」。
    """
    if not kernel:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current["confirmed"] or current["kernel"]

    if not contract:
        try:
            stored_contract = await contract_document_service.get_contract_document(
                session, project_id
            )
            contract = (
                stored_contract.document.model_dump(mode="json")
                if hasattr(stored_contract.document, "model_dump")
                else (stored_contract.document if isinstance(stored_contract.document, dict) else None)
            )
        except Exception:
            contract = None

    if not opening:
        opening = await opening_service.get_raw_opening_conditions(session, project_id)

    if not genesis:
        genesis = await genesis_service.get_genesis(session, project_id)

    if not bible:
        # v3 存储 -> 旧形状；老项目没有 v3 行时 store 自带回退。
        from app.services import bible_store

        document = await bible_store.load_document(session, project_id)
        if document:
            bible = document
    return kernel, bible, contract, opening, genesis


_IN_FLIGHT_PROJECT_TASKS: set[str] = set()


@router.post(
    "/projects/{project_id}/architecture/generate",
    response_model=ArchitectureGenerateResponse,
)
async def generate_architecture_draft(
    project_id: str,
    payload: ArchitectureGenerateRequest,
    session: SessionDep,
    user: UserDep,
) -> ArchitectureGenerateResponse:
    """第 7 步：生成 Narrative Architecture（设计文档 §3）。

    返回 `{document, source, problems}`，**不落库**：产物是作者要确认的叙事
    设计草案。确认走 `/architecture/confirm`，建书时带 `architecture` 一起落库。

    只接受已确认的上游。没有 Genesis 就直接拒绝：架构要回答「从这一刻出发，
    故事怎么走完」，缺了这一刻只能凭空造一个开局。
    """
    task_key = f"architecture:{project_id}"
    if task_key in _IN_FLIGHT_PROJECT_TASKS:
        raise HardValidationFailed(
            "叙事架构正在设计生成中，请勿重复发起请求。",
            details={"project_id": project_id, "in_flight": True},
        )
    _IN_FLIGHT_PROJECT_TASKS.add(task_key)
    try:
        await project_service.get_project(session, project_id, str(user["id"]))
        kernel, bible, contract, opening, genesis = await _resolve_architecture_inputs(
            session,
            project_id,
            kernel=payload.kernel,
            bible=payload.bible,
            contract=payload.contract,
            opening=payload.opening_conditions,
            genesis=payload.genesis,
        )
        if not opening:
            raise HardValidationFailed(
                "还没有开局条件：叙事架构要从一个已确认的时间锚点出发，"
                "先在第 5 步定下「故事从哪一刻开始」。",
                details={"project_id": project_id, "missing": "opening_conditions"},
            )
        if not genesis:
            raise HardValidationFailed(
                "还没有初始世界状态：叙事架构要回答「从这一刻出发故事怎么走完」，"
                "先在第 6 步生成并确认 Genesis。",
                details={"project_id": project_id, "missing": "genesis"},
            )

        versions = await architecture_service.collect_source_versions(
            session, project_id, kernel=kernel, opening=opening, genesis=genesis
        )
        result = await architecture_service.compile_architecture(
            kernel=kernel,
            bible=bible,
            contract=contract,
            opening=opening,
            genesis=genesis,
            project_id=project_id,
            source_versions=versions,
            session=session,
            user_id=str(user["id"]),
        )
        # 用模型再收一次：`normalize_architecture` 负责收成合法值，这里负责
        # 「收完之后必须长成这样」，坏字段过不了这一关。
        repaired_result, _ = align_dict_to_schema(result, ArchitectureGenerateResponse)
        try:
            return ArchitectureGenerateResponse.model_validate(repaired_result)
        except ValidationError as exc:
            # 裸 `model_validate` 落到全局 handler 就是 500：作者等了三分多钟，
            # 只拿到一句「服务内部错误」，也看不出该重试还是该改输入。
            # 这次什么都没写库，属于「可以失败但必须说清楚」，用 422 + 缺失清单。
            missing = [
                ".".join(str(part) for part in err["loc"]) or "(root)"
                for err in exc.errors()
            ]
            logger.warning(
                "architecture: 生成结果过不了响应模型，missing=%s", missing
            )
            raise HardValidationFailed(
                "叙事架构生成结果不完整（缺少 "
                + "、".join(missing[:5])
                + "），请重试一次；这次没有写入任何数据。",
                details={"missing_fields": missing, "label": "Narrative Architecture"},
            ) from exc
    finally:
        _IN_FLIGHT_PROJECT_TASKS.discard(task_key)


@router.post(
    "/projects/{project_id}/architecture/reopen",
    response_model=ArchitectureView,
)
async def reopen_architecture_document(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> ArchitectureView:
    """已确认的叙事架构退回草案，允许重新生成。

    只允许在还没有章节、没有正式规划版本时退回。建书后拒绝：章节与规划都是
    照着这份设计写的，覆盖等于让它们指向一份不存在的结构。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await architecture_service.reopen_architecture(session, project_id)
    _, bible, contract, opening, _genesis = await _resolve_architecture_inputs(
        session,
        project_id,
        kernel=None,
        bible=None,
        contract=None,
        opening=None,
        genesis=None,
    )
    return architecture_service.build_view(
        result["document"],
        bible=bible,
        opening=opening,
        contract=contract,
        can_reopen=True,
    )


@router.post(
    "/projects/{project_id}/architecture/confirm", response_model=ArchitectureView
)
async def confirm_architecture_document(
    project_id: str,
    payload: ArchitectureConfirmRequest,
    session: SessionDep,
    user: UserDep,
) -> ArchitectureView:
    """作者确认叙事架构：草案 → 已确认，并落库。

    确认之后禁止被草案覆盖：下游 Planning 已经照着它写了细纲，覆盖等于让那些
    细纲指向一份不存在的设计。要改只能开修订版本。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    _, bible, contract, opening, _genesis = await _resolve_architecture_inputs(
        session,
        project_id,
        kernel=None,
        bible=payload.bible,
        contract=payload.contract,
        opening=payload.opening_conditions,
        genesis=None,
    )
    result = await architecture_service.confirm_architecture(
        session,
        project_id,
        document=payload.document,
        bible=bible,
        opening=opening,
        contract=contract,
    )
    return architecture_service.build_view(
        result["document"], bible=bible, opening=opening, contract=contract
    )


@router.get("/projects/{project_id}/architecture", response_model=ArchitectureView)
async def get_architecture_view(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> ArchitectureView:
    """读这本书的叙事架构。

    立项期返回 `document=null`：草案在前端，确认后才落库。
    `document=null` 而书已建好，说明是老项目（那时还没有这一列）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    document = await architecture_service.get_architecture(session, project_id)
    _, bible, contract, opening, _genesis = await _resolve_architecture_inputs(
        session,
        project_id,
        kernel=None,
        bible=None,
        contract=None,
        opening=None,
        genesis=None,
    )
    lock_reason = await architecture_service.architecture_lock_reason(
        session, project_id
    )
    confirmed = bool(document and document.get("design_status") == "confirmed")
    return architecture_service.build_view(
        document,
        bible=bible,
        opening=opening,
        contract=contract,
        can_reopen=confirmed and lock_reason is None,
        locked_reason=lock_reason if confirmed else None,
    )


@router.get("/projects/{project_id}/contract/baseline-v0")
async def get_contract_baseline_v0(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """阶段一编译：生成 Baseline Contract v0。"""
    from app.services import contract_compiler

    await project_service.get_project(session, project_id, str(user["id"]))
    return await contract_compiler.compile_baseline_v0(session, project_id)


@router.get("/projects/{project_id}/contract/compiled-v1")
async def get_contract_compiled_v1(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """阶段二编译：生成 Compiled Contract v1。"""
    from app.services import contract_compiler

    await project_service.get_project(session, project_id, str(user["id"]))
    return await contract_compiler.compile_plan_v1(session, project_id)


class CompileBaselineV2Request(BaseModel):
    kernel: dict[str, Any] | None = None
    bible: dict[str, Any] | None = None
    genesis: dict[str, Any] | None = None
    opening: dict[str, Any] | None = None


@router.post("/projects/{project_id}/contract/v2/compile-baseline")
async def compile_baseline_contract_v2(
    project_id: str,
    payload: CompileBaselineV2Request,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """第 6 步：把已确认的 Kernel + Genesis + Bible 编译成创作契约。

    契约只写**后续创作必须遵守的规则**（八类约束 + 等级 + 依据），不写故事
    设定、也不写剧情规划：人物与规则属于圣经，开局事实属于 Genesis，章节
    路标属于规划。这些东西各有唯一权威，契约只引用它们的字段路径。
    """
    await project_service.get_project(session, project_id, str(user["id"]))

    # 没有内核就不能立约：契约的每一条都必须能指回已确认的意图，
    # 否则就是一整页 AI 自己编的规则。
    kernel = payload.kernel
    if not kernel:
        current_k = await kernel_service.current_kernel(session, project_id)
        kernel = current_k.get("confirmed")
    if not kernel:
        raise Conflict(
            "故事内核还没有确认，不能编译创作契约（契约的每条规则都必须能追溯回已确认的内核）",
            details={"project_id": project_id},
        )

    bible = payload.bible
    if not bible:
        stored = await project_service.get_bible(session, project_id)
        bible = (stored or {}).get("bible") or stored
    if not bible:
        raise Conflict(
            "故事圣经还没有确认，不能编译创作契约",
            details={"project_id": project_id},
        )

    genesis = payload.genesis
    if not genesis:
        g_view = await genesis_service.get_genesis_view(session, project_id)
        genesis = g_view.document.model_dump(mode="json") if g_view.document else None

    # `opening` 只保留给旧调用方：新契约不写开局禁区，禁区属于 Genesis。
    result = await arch_contract_constitution.compile_contract(
        session,
        project_id,
        contract_type="baseline",
        kernel=kernel,
        bible=bible,
        genesis=genesis or {},
    )

    try:
        saved = await contract_document_service.write_contract_document(
            session, project_id, result["contract"]
        )
        await session.commit()
        logger.info(
            "contract: 编译落库 %s 版，%s 条规则",
            project_id,
            len(saved.get("document", {}).get("narrative_constraints") or {}),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to auto-persist baseline contract: %s", exc)

    return {
        "contract": result["contract"],
        "problems": [
            {"rule_id": "", "issue": problem} for problem in result["problems"]
        ],
    }


class BibleSyncRequest(BaseModel):
    architecture: dict[str, Any]
    plan: dict[str, Any]
    bible: dict[str, Any] | None = None


@router.post("/projects/{project_id}/bible/sync")
async def sync_bible_patch(
    project_id: str,
    payload: BibleSyncRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """Bible Sync：对比细纲与 Bible，生成增量补丁并合入 Bible。"""
    await project_service.get_project(session, project_id, str(user["id"]))

    bible = payload.bible
    if not bible:
        stored = await project_service.get_bible(session, project_id)
        bible = (stored or {}).get("bible") or stored

    patch = await bible_sync_service.generate_bible_sync_patch(
        session=session,
        user_id=str(user["id"]),
        bible=bible,
        architecture=payload.architecture,
        plan=payload.plan,
    )

    updated_bible, new_char_guards = bible_sync_service.apply_bible_patch(
        bible=bible,
        patch=patch,
    )

    return {
        "patch": patch.model_dump(mode="json"),
        "updated_bible": updated_bible.model_dump(mode="json"),
        "new_character_guards": [g.model_dump(mode="json") for g in new_char_guards],
    }


class InitRuntimeStateRequest(BaseModel):
    genesis: dict[str, Any]
    bible: dict[str, Any]
    contract: dict[str, Any] | None = None
    architecture: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None


@router.post("/projects/{project_id}/runtime-state/v2/init")
async def init_runtime_state_endpoint(
    project_id: str,
    payload: InitRuntimeStateRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """确定性初始化 Runtime State v2.0 (state_version=0)。"""
    await project_service.get_project(session, project_id, str(user["id"]))

    runtime_state = runtime_state_service.init_runtime_state_v2(
        story_id=project_id,
        genesis=payload.genesis,
        bible=payload.bible,
        contract=payload.contract,
        architecture=payload.architecture,
        plan=payload.plan,
    )

    return {
        "runtime_state": runtime_state.model_dump(mode="json"),
    }

