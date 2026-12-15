"""开书四步确认：Kernel → Bible → Genesis → Planning+Contract。

方案把建书拆成四道确认门，每道门的产物在下游都被当成**权威**引用：

1. Kernel 决定故事身份；
2. Bible 决定世界与规则；
3. Genesis + Opening 决定故事从哪一刻、以什么状态开始；
4. Planning + Contract 决定未来怎么走、什么算违规。

旧向导是 8 步，每一步都「先生成再确认」，但确认之后没有版本记录，后面改了也
看不出来。这里保留「生成 → 作者确认」的节奏，同时把确认结果写进各自的权威表，
并让每一步都能单独重跑（作者回头改 Bible 不需要重走整条向导）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, HardValidationFailed, NotFound
from app.db.session import fetch_one
from app.schemas.contracts import OnboardingCompleteRequest
from app.services import genesis as genesis_service
from app.services import bible_spec, bible_store
from app.services import contract_document as contract_document_service
from app.services import document_envelope as doc_envelope
from app.services import kernel as kernel_service
from app.services import onboarding as legacy_onboarding
from app.services import opening_conditions as opening_service
from app.services.arch_v2 import contract_constitution, documents, provenance, unknown
from app.services.character_roles import normalize_character_role
from app.services.common import transaction

STEPS = ("kernel", "bible", "genesis", "contract", "planning")


#: 中文题材标签 → `genres.code`。内核里的 `primary_genre` 是模型写的标签（"末世"），
#: 而 `projects.genre_primary` 是带 FK 的代码列，建书时只能反查回代码。
#: 这张表放在这里而不是解析服务里：解析节点已经下线，但「标签换代码」是建书必需的纯映射。
GENRE_CODE_BY_LABEL: dict[str, str] = {
    "末世": "apocalypse",
    "都市": "modern_city",
    "玄幻": "xuanhuan",
    "仙侠": "xianxia",
    "科幻": "scifi",
    "历史": "history",
    "游戏": "game",
    "无限流": "infinite_flow",
    "悬疑": "suspense",
    "时间循环": "time_loop",
    "轻喜剧": "light_comedy",
    "言情": "romance",
    "热血": "hot_blooded",
    "日常": "slice_of_life",
    "复仇爽": "revenge",
}


async def state(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """四道门各自走到哪里。前端开书页只读这一份。"""
    project = await fetch_one(
        session,
        """
        SELECT id, title, seed_idea, genre_primary, platform_id, tone,
               kernel_version, contract_version, bible_version, state_version
        FROM projects WHERE id = :pid
        """,
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    kernel = await kernel_service.current_kernel(session, project_id)
    # Kernel 的草稿可能只存在于文档信封（`reset_working_draft` 不写
    # `projects.kernel`）。只看列里的 `lifecycle_status` 会把「刚生成、还没确认」
    # 误判成已确认，页面上「下一步」于是绕过审计直接进 Bible。
    kernel_pointer = await fetch_one(
        session,
        """
        SELECT confirmed_version, working_version
          FROM project_doc_pointers
         WHERE project_id = :pid AND doc_type = 'kernel'
        """,
        pid=project_id,
    )
    kernel_doc = kernel.get("kernel") or {}
    kernel_confirmed = (
        int(kernel.get("version") or 0) > 0
        and not bool(kernel.get("has_draft"))
        and kernel_doc.get("lifecycle_status") == "confirmed"
    )
    if kernel_pointer is not None:
        kernel_confirmed = kernel_confirmed and (
            kernel_pointer.get("confirmed_version") is not None
            and int(kernel_pointer["working_version"])
            == int(kernel_pointer["confirmed_version"])
        )
    bible = await documents.current_bible(session, project_id)
    genesis = await fetch_one(
        session,
        "SELECT genesis, setup_state FROM projects WHERE id = :pid",
        pid=project_id,
    )
    drafts = ((genesis or {}).get("setup_state") or {}).get("drafts") or {}
    contract_confirmed = bool(drafts.get("contract_confirmed")) or int(project["contract_version"] or 0) > 0
    genesis_step = await _genesis_step(
        session, project_id, (genesis or {}).get("genesis"), bible
    )

    plan = await fetch_one(
        session,
        """
        SELECT id, version FROM plan_versions
        WHERE project_id = :pid AND is_current = TRUE
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    steps = {
        "kernel": {
            "done": kernel_confirmed,
            "version": int(project["kernel_version"] or 0),
            "status": "confirmed" if kernel_confirmed else "draft",
            "problems": kernel.get("problems") or [],
        },
        "bible": {
            "done": bible is not None and bible["status"] == "confirmed",
            "version": (bible or {}).get("version") or 0,
            "status": (bible or {}).get("status"),
            "document": (bible or {}).get("document"),
            # 骨架还是已扩写：界面据此决定扩写字段是「待补」还是「真缺」。
            "phase": (bible or {}).get("phase"),
            # 当前内容是否已有一份**通过且没过期**的审计。这是「下一步」能不能
            # 跳过审计的唯一依据——不能再用「lifecycle_status 像不像已确认」去猜。
            "audit_current": await doc_envelope.audit_is_current(
                session, project_id, "bible"
            ),
        },
        "genesis": genesis_step,
        "contract": {
            "done": contract_confirmed,
            "version": int(project["contract_version"] or 0),
            "document": drafts.get("contract"),
        },
        "planning": {
            "done": bool(plan),
            "plan_version": int((plan or {}).get("version") or 0),
            "contract_version": int(project["contract_version"] or 0),
        },
    }
    return {
        "project_id": project_id,
        "project": {
            "title": project["title"],
            "seed_idea": project["seed_idea"],
            "genre_primary": project["genre_primary"],
            "platform_id": project["platform_id"],
            "tone": project["tone"],
        },
        "steps": steps,
        "next_step": _next_step(steps),
        "bible_version": int(project["bible_version"] or 0),
        "state_version": int(project["state_version"] or 0),
    }


def _next_step(steps: dict[str, Any]) -> str | None:
    for step in STEPS:
        if not steps[step]["done"]:
            return step
    return None


async def _genesis_step(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any] | None,
    bible: dict[str, Any] | None,
) -> dict[str, Any]:
    """初始状态这一步到底算不算「做完」。

    「`projects.genesis` 有值」只说明它**存在**，不说明它**还有效**。圣经重生成
    之后，旧初始状态描述的是一个已经不存在的世界，界面却仍然显示「已完成」，
    作者会直接跳到扩写，带着一份错位的开局往下走。

    所以这里比三件事：记录的上游版本、当前工作版本、以及两版圣经的**骨架字段**
    有没有实质差异。只有骨架变了才要求重新校验——扩写细节改了不影响初始状态，
    因为 Genesis 在流水线上先于扩写，它从来只读骨架。
    """
    if not document:
        return {"done": False, "status": "missing", "stale_reason": None, "document": None}

    upstream = document.get("upstream")
    upstream = upstream if isinstance(upstream, dict) else {}
    recorded = int(upstream.get("bible_version") or 0)
    current = int((bible or {}).get("version") or 0)
    base = {"document": document, "upstream_bible_version": recorded, "bible_version": current}

    if str(document.get("lifecycle_status") or "") != "confirmed":
        return {**base, "done": False, "status": "draft", "stale_reason": None}

    if not recorded:
        # 旧数据：没有记录来源就无从判断。要求重新校验一次，而不是默认它还有效。
        return {
            **base,
            "done": False,
            "status": "needs_revalidation",
            "stale_reason": "初始状态没有记录所依据的圣经版本（旧数据），无法确认是否仍然一致",
        }

    if recorded == current:
        return {**base, "done": True, "status": "confirmed", "stale_reason": None}

    previous = await bible_store.get_bible(session, project_id, recorded)
    latest = await bible_store.get_bible(session, project_id, current) if current else None
    if previous is None or latest is None:
        return {
            **base,
            "done": False,
            "status": "needs_revalidation",
            "stale_reason": f"圣经已更新到 v{current}，初始状态基于 v{recorded}",
        }

    scope = bible_spec.change_scope(previous.to_legacy_dict(), latest.to_legacy_dict())
    if bible_spec.PHASE_SKELETON in scope:
        return {
            **base,
            "done": False,
            "status": "needs_revalidation",
            "stale_reason": (
                f"圣经骨架已从 v{recorded} 更新到 v{current}，"
                "初始状态需要按新骨架重新校验"
            ),
        }
    # 只动了扩写字段：Genesis 读不到这些字段，初始状态仍然成立。
    return {**base, "done": True, "status": "confirmed", "stale_reason": None}


async def confirm_kernel(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str,
    kernel: dict[str, Any] | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    """第一步：确认故事身份。`kernel` 给了就先原样保存（作者改过的草案）。"""
    if kernel:
        saved = await kernel_service.save_kernel(
            session, project_id, kernel, source=kernel_service.SOURCE_AUTHOR
        )
        version = int((saved.get("kernel") or {}).get("version") or 0)
    if version is None:
        row = await fetch_one(
            session, "SELECT kernel_version FROM projects WHERE id = :pid", pid=project_id
        )
        version = int((row or {}).get("kernel_version") or 0)
    result = await kernel_service.confirm_kernel(
        session, project_id, version=version, user_id=user_id
    )
    return {
        "step": "kernel",
        "kernel": result["kernel"],
        "contract_version": (result.get("contract") or {}).get("version"),
        "clauses": len(result.get("clauses") or []),
    }


async def confirm_bible(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str,
    document: dict[str, Any],
    change_reason: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """第二步：确认 Bible 文档，并编出 Baseline Contract（只读预览）。

    Baseline 阶段没有 Planning，所以契约只能是「身份 + 世界 + 规则 + 初始事实」；
    它照常返回给作者看，但不落闸门——闸门要等 Structural 版（第 4 步）。
    """
    if not isinstance(document, dict) or not document:
        raise Conflict("Bible 文档为空，不能确认", details={"project_id": project_id})

    from app.services import bible as bible_service
    from app.services.quality import check_bible_report

    clean_document = bible_service.standardize_bible_document(document)

    # 最后一次硬校验。
    #
    # `hard_rules` / `must_hide_until_reveal` / 道具外观 / 人物外貌这些**扩写期**
    # 字段，在骨架闸门里是被刻意跳过的（那时它们本来就还没生成）。但确认时再跳过，
    # 就没有任何地方 fail-closed 校验它们了：扩写漏了照样能确认，正文于是能力无限
    # 膨胀、谜底第一段就写出来。作者要带着缺口走，必须显式 force。
    if not force:
        current = await kernel_service.current_kernel(session, project_id)
        report = check_bible_report(clean_document, current["confirmed"] or current["kernel"])
        if report.blocking:
            raise HardValidationFailed(
                "故事圣经还没补齐，先补全再确认（以下字段为空，正文只能现编）：\n- "
                + "\n- ".join(report.blocking[:10]),
                details={
                    "label": "Novel Bible",
                    "gate": "bible_closure",
                    "problems": report.blocking,
                    "advisory": report.advisory,
                },
            )

    version_row = await documents.write_bible_document(
        session,
        project_id,
        clean_document,
        status="draft",
        source="author_confirmed",
        change_reason=change_reason or "开书第二步确认",
        user_id=user_id,
    )
    confirmed = await documents.confirm_bible_document(
        session, project_id, user_id=user_id
    )
    # Bible 确认后直接推进到开局状态任务，不执行前置 contract baseline 编译
    await provenance.mark_downstream_stale(
        session,
        project_id,
        source_object_type="story_bible",
        source_object_id=confirmed["id"],
        source_version=confirmed["version"],
        reason="Bible 在开书阶段被确认",
    )
    await unknown.refresh(session, project_id)
    return {
        "step": "bible",
        "bible": {
            "id": confirmed["id"],
            "version": confirmed["version"],
            "status": confirmed["status"],
        },
        "drafted_version": version_row["version"],
        "baseline_contract": None,
        "baseline_problems": [],
    }


async def confirm_genesis(
    session: AsyncSession,
    project_id: str,
    *,
    genesis: dict[str, Any],
    opening_conditions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """冻结初始状态。Genesis 写入即不可重写，所以确认标志由代码强制。

    前端传上来的通常还是**草案**：作者按的是「确认」按钮，不是「手改
    lifecycle_status」。所以确认动作必须由服务端跑完整校验（在场一致性、
    未初始化域），再把 `confirmed` 写回去。
    """
    chosen_shot: dict[str, Any] = {}
    if opening_conditions:
        selection, problems = opening_service.validate_selection(opening_conditions)
        if problems:
            raise Conflict(
                "开局选择不完整，不能冻结 Genesis",
                details={"problems": problems},
            )
        selection.confirmed = True
        chosen_shot = opening_service.resolve_opening_option(
            selection.model_dump(mode="json")
        )
        await opening_service.write_selection(session, project_id, selection)

    if str(genesis.get("lifecycle_status") or "") != "confirmed":
        confirmed = await genesis_service.confirm_genesis(
            session,
            project_id,
            document=genesis,
        )
        genesis = confirmed["document"]
    genesis_model = genesis_service.enforce_confirmed(genesis)
    async with transaction(session):
        written = await genesis_service.write_genesis(session, project_id, genesis_model)
    await unknown.refresh(session, project_id)
    return {
        "step": "genesis",
        "genesis": written,
        "opening_shot": chosen_shot or None,
    }


async def confirm_contract(
    session: AsyncSession,
    project_id: str,
    *,
    contract: dict[str, Any],
) -> dict[str, Any]:
    """第四步：确认 Baseline Contract v2.0。"""
    import json
    from sqlalchemy import text

    if not isinstance(contract, dict) or not contract:
        raise Conflict("Contract 为空，不能确认", details={"project_id": project_id})
    # 文风护栏是整本书的宪法：缺 style_and_tone_guard / tone_rules 的契约不能确认。
    # 以前确认环节什么都不查，一份没有文风约束的契约直接落库，运行时只打 WARNING。
    if not contract_document_service.is_structural_contract(contract):
        guard_errors = contract_constitution.contract_style_guard_problems(contract)
        if guard_errors:
            raise HardValidationFailed(
                "这份契约缺少文风护栏（style_and_tone_guard.tone_rules），不能确认。"
                "请重新编译契约后再确认。",
                details={"project_id": project_id, "errors": guard_errors},
            )
    row = await fetch_one(session, "SELECT setup_state FROM projects WHERE id = :pid", pid=project_id)
    setup = (row or {}).get("setup_state") or {}
    drafts = setup.get("drafts") or {}
    drafts["contract"] = contract
    drafts["contract_confirmed"] = True
    setup["drafts"] = drafts
    setup["step"] = 5
    await session.execute(
        text("UPDATE projects SET setup_state = CAST(:setup AS JSONB) WHERE id = :pid"),
        {"setup": json.dumps(setup, ensure_ascii=False), "pid": project_id},
    )
    return {
        "step": "contract",
        "contract": contract,
        "confirmed": True,
    }



async def propose_opening(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str,
    kernel: dict[str, Any] | None = None,
    preferences: list[str] | None = None,
    avoid: list[str] | None = None,
    opening_style: str | None = None,
    manual_opening: str | None = None,
) -> dict[str, Any]:
    """给出 3 个平行的 t=0 开局候选（或把作者手写的开局实例化成 1 张卡）。

    **不落库**：这一步只发生在内核之后、Bible 之前，所以没有 Bible 可读。
    """
    if not kernel:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current.get("confirmed") or current.get("kernel")
    return await opening_service.propose_opening_options(
        session,
        project_id,
        kernel=kernel,
        user_preference=list(preferences or []),
        avoid=list(avoid or []),
        opening_style=opening_style,
        manual_opening=manual_opening,
        user_id=user_id,
    )


async def build_opening_pack(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str,
    option: dict[str, Any] | None = None,
    manual_opening: str | None = None,
    kernel: dict[str, Any] | None = None,
    opening_style: str | None = None,
    variation_axis: str = "stage",
    force: bool = False,
) -> dict[str, Any]:
    """作者选定一张 t=0 卡后，一次生成开局包：最小 Bible 骨架 + Genesis。

    对作者是一个动作；对工程也是**一次**模型调用（`generate_opening_pack`）。

    为什么能一次：骨架里真正被 Genesis 消费的只有「t=0 在场的人」与「开局
    地点」，完整人物/势力/场景/谜题留到第 5 步扩写（那里允许新增实体）。于是
    同一份 JSON 里先写 `bible`、再写 `genesis`，Genesis 引用的 ID 就在它
    刚写下的那份骨架里，不必靠第二次调用来对齐。

    落库分开：Bible → `bibles` / `bible_*`；Genesis → `projects.genesis`；
    选中的卡 → `projects.opening_conditions`。没有新的数据结构。
    """
    from app.services import bible as bible_service
    from app.services import bible_pipeline
    from app.schemas.opening_conditions import (
        build_protagonist_core,
        fill_protagonist_name,
        OpeningProposal,
        OpeningSelection,
        OpeningShot,
    )
    from app.services import protagonist_core as protagonist_service

    if not kernel:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current.get("confirmed") or current.get("kernel")
    if not kernel:
        raise Conflict("还没有已确认的故事内核，不能生成开局包", details={"project_id": project_id})

    # 作者手写：那句话本身就是一个镜头，整理成四项（时刻/画面/优势/代价），
    # 与选中候选走完全相同的下游流程。
    manual_text = str(manual_opening or "").strip()
    if manual_text:
        instantiated = await opening_service.propose_opening_options(
            session,
            project_id,
            kernel=kernel,
            opening_style=opening_style,
            manual_opening=manual_text,
            user_id=user_id,
        )
        proposal = OpeningProposal.model_validate(instantiated["proposal"])
        shot = proposal.options[0]
    else:
        if not isinstance(option, dict) or not option:
            raise HardValidationFailed(
                "没有选中的开局镜头：先选一个开局，或自己写一句开局。",
                details={"field": "option"},
            )
        shot = OpeningShot.model_validate(option)

    shot_dict = shot.model_dump(mode="json")
    shot_dict["manual_opening"] = manual_text
    shot_block = opening_service.render_opening_shot(shot_dict)

    # 主角身份在 Kernel 定，Bible 只定名字与外形——不把「身份」交给骨架重新创作。
    # 这段约束直接拼进蓝图 USER 提示词里 `{constraints}` 那个槽位，不另起一节：
    # Kernel 已经完整展示在提示词上方，再抄一遍身份/目标只是回声。
    core = build_protagonist_core(kernel)

    # 1. 一次调用：最小 Bible 骨架 + t=0 初始状态。开局镜头整段当硬约束喂进去，
    #    骨架必须承接镜头里出现的人与地。
    ctx = await bible_pipeline.build_context(
        session,
        project_id,
        kernel=kernel,
        constraints=(
            "## 开局镜头（Bible 骨架必须承接这一幕）\n"
            + shot_block
            + "\n- 镜头里只写「主角」：他是 Kernel 里的那个人，不是你新造的角色。\n"
            + "- 主角的正名、外形、性格细节由你补；身份与核心目标以 Kernel 为准，不得改写。\n"
            + "- 镜头里出现的配角，你负责给他们正式名字与身份，并作为 Bible 角色存在。\n"
            + "- 镜头所在的场景必须作为 Bible 地点存在。\n"
            + "- 镜头没提到的人、物、势力、规矩都不必为了填满骨架而编：只写这个故事真正需要的。\n"
        ),
    )
    pack = await bible_pipeline.generate_opening_pack(
        session, project_id, ctx, user_id=user_id
    )
    aggregate = pack["aggregate"]
    if not isinstance(aggregate, bible_store.BibleAggregate):
        raise HardValidationFailed(
            "开局包生成失败：没有拿到 Bible 骨架，请重试",
            details={"problems": pack.get("problems") or []},
        )
    bible_problems = list(pack.get("problems") or [])
    # 下游（身份校验、Genesis、落库）一律用 dict：`build_context` / `skeleton_only`
    # 读的都是字典形状，模型对象传进去会被当成"没有"。
    bible_document = bible_service.normalize_bible(aggregate.to_legacy_dict()).model_dump(
        mode="json"
    )

    # 骨架可能把主角换成了别人。身份与目标是作者在第 2 步确认过的东西，
    # 这里不接受模型改写——驳回比让作者在第 5 步发现人不对要好。
    identity_problems = protagonist_service.protagonist_identity_problems(
        bible_document, core
    )
    if identity_problems:
        raise HardValidationFailed(
            "故事圣经把主角身份改写了：" + "；".join(identity_problems),
            details={"field": "characters", "problems": identity_problems},
        )

    # 2. Genesis 那半边已经在手上的 payload 里，编译而不是再调一次模型。
    if not pack.get("genesis_payload"):
        raise HardValidationFailed(
            "开局包没有返回初始状态（Genesis）：请重试", details={"step": "genesis"}
        )
    genesis_result = await genesis_service.compile_genesis_from_payload(
        payload=pack["genesis_payload"],
        bible=bible_document,
        opening_shot=shot_dict,
        project_id=project_id,
        session=session,
    )
    genesis_document = genesis_result["document"]
    genesis_document["lifecycle_status"] = "confirmed"

    # 3. 三份产物一起落库（形状各自不变）。
    selection = OpeningSelection(
        variation_axis="manual" if manual_text else (variation_axis or "stage"),
        options=[shot],
        chosen_option_id=shot.option_id,
        manual_opening=manual_text,
        protagonist=fill_protagonist_name(core, bible_document),
        confirmed=True,
    )
    async with transaction(session):
        await opening_service.write_selection(session, project_id, selection)
        await genesis_service.write_genesis(session, project_id, genesis_document)

    await unknown.refresh(session, project_id)
    return {
        "step": "opening",
        "selection": selection.model_dump(mode="json"),
        "chosen": shot_dict,
        "bible": bible_document,
        "bible_lifecycle": aggregate.lifecycle_status,
        "bible_problems": bible_problems,
        "genesis": genesis_document,
        "genesis_source": genesis_result.get("source", "model"),
        "problems": [*bible_problems, *(genesis_result.get("problems") or [])],
    }


async def _lookup_ok(session: AsyncSession, *, table: str, column: str, value: Any) -> str | None:
    """`value` 是否是 `table.column` 里真实存在的一行；是就原样返回。"""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    row = await fetch_one(
        session,
        f"SELECT {column} AS v FROM {table} WHERE {column} = :value",
        value=candidate,
    )
    return row["v"] if row else None


async def _reference_defaults(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """开书页没填的可选引用，回落时能查到的既有值。"""
    row = await fetch_one(
        session,
        "SELECT genre_primary, platform_id, setup_state FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    drafts = (row.get("setup_state") or {}).get("drafts") or {}
    return {
        "genre_primary": row.get("genre_primary"),
        "platform_id": row.get("platform_id"),
        "drafts": drafts if isinstance(drafts, dict) else {},
    }


async def _resolve_genre_primary(
    session: AsyncSession,
    project_id: str,
    *,
    requested: Any,
    kernel: dict[str, Any] | None,
) -> str | None:
    """把开书请求里的题材收成一个**一定能过外键**的值。

    `projects.genre_primary` 上有 `genres.code` 外键，所以空串和未知代码都写不
    进去（整张建书事务会被 FK 打回）。作者在页面上选「由系统根据创意判断」
    时前端发的是空串，这时按「草稿里推断出的题材 → 项目行已有的值 → 内核里的
    题材」回落；全都对不上就留空——这一列允许 NULL，硬编一个题材反而会让书
    归错类。
    """
    defaults = await _reference_defaults(session, project_id)

    candidate = (requested or "").strip() if isinstance(requested, str) else ""
    if candidate:
        code = await _lookup_ok(session, table="genres", column="code", value=candidate)
        if not code:
            raise HardValidationFailed(
                f"未知题材代码：{candidate}（可选值见 genres.code）",
                details={"field": "genre_primary", "value": candidate},
            )
        return code

    for value in (defaults["drafts"].get("genre_primary"), defaults["genre_primary"]):
        code = await _lookup_ok(session, table="genres", column="code", value=value)
        if code:
            return code

    # 内核里的题材是中文标签（或作者直接写的代码），反查一次。请求里没带内核
    # 就用库里已确认的那一份——建书页的第 4 步只回传规划与契约，不重传内核。
    if not kernel:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current.get("confirmed") or current.get("kernel")
    label = _kernel_genre_label(kernel)
    if label:
        code = await _lookup_ok(session, table="genres", column="code", value=label)
        if not code:
            code = await _lookup_ok(
                session,
                table="genres",
                column="code",
                value=GENRE_CODE_BY_LABEL.get(label),
            )
        if code:
            return code
    return None


def _kernel_genre_label(kernel: dict[str, Any] | None) -> str | None:
    """内核 `story_identity.primary_genre`；模型可能给标签也可能给代码。"""
    if not isinstance(kernel, dict):
        return None
    identity = kernel.get("story_identity")
    if not isinstance(identity, dict):
        return None
    value = identity.get("primary_genre")
    # 旧文档是 `{value, status, source}`；新文档直接是字符串。
    if isinstance(value, dict):
        value = value.get("value")
    return value.strip() if isinstance(value, str) and value.strip() else None


async def _resolve_platform_id(
    session: AsyncSession, project_id: str, *, requested: Any
) -> str | None:
    """同上：`platform_id` 有 `platform_profiles.id` 外键，空串同样写不进去。"""
    candidate = (requested or "").strip() if isinstance(requested, str) else ""
    if candidate:
        platform = await _lookup_ok(
            session, table="platform_profiles", column="id", value=candidate
        )
        if not platform:
            raise HardValidationFailed(
                f"未知平台：{candidate}（可选值见 platform_profiles.id）",
                details={"field": "platform_id", "value": candidate},
            )
        return platform
    defaults = await _reference_defaults(session, project_id)
    return await _lookup_ok(
        session, table="platform_profiles", column="id", value=defaults["platform_id"]
    )


def _adopt_compiled_contract(document: dict[str, Any]) -> dict[str, Any]:
    """接一份**已经编译过**的契约，顺手把它投影成闸门条款。不调模型。

    `as_contract_document` 的投影是有损的（`judge` / `params` / `enforceable`
    不进文档），但判定器是 `_bind_judge(level, rule)` 按规则文本**确定性**绑定的，
    `normalize_contract` 能把它们原样算回来——所以这里既保住了「文档与条款是
    同一批规则的两种投影」，也不必再跑一次模型。

    文档本身原样采用：作者在第 5 步确认的是它，落库的就必须是它。
    """
    if contract_document_service.is_structural_contract(document):
        # 旧 StoryContractV2 不经过八类规整，投影不出条款，交给下游按形状处理。
        return {"contract": document, "clauses": [], "problems": []}
    normalized, problems = contract_constitution.normalize_contract(document)
    return {
        "contract": document,
        "clauses": contract_constitution.runtime_clauses(normalized),
        "problems": problems,
    }


async def finalize(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """最后一步：Planning + Contract 一起确认，然后开书。

    `payload` 直接复用 `OnboardingCompleteRequest` 的字段（书名/规划/契约/
    Genesis/架构）。这里额外做两件旧向导没做的事：

    - 把契约文档投影成闸门条款并**落库**（`contract_clauses` +
      `contract_documents`），让闸门从第一章起就有判定器可查。契约本身在第 5 步
      已经编译过，这里**不再重跑模型**；
    - 把 Bible 文档确认与依赖边登记补齐，Provenance 页面才能回答「改 Bible
      会影响哪些章」。
    """
    # 这里**不再**要求 `payload.plan`：那是建书期预排的三章细纲，已经下线。
    # 局面卡属于导演台（第一章在第一次打开导演台时现场排，第二章起在上一章
    # 结算后现场排），建书只负责把项目、Bible、Genesis 与契约入库。
    payload = {
        **payload,
        "plan": payload.get("plan") or {"volume_title": "第一卷：开篇", "chapters": []},
    }

    bible = await documents.current_bible(session, project_id)
    if not bible:
        raise Conflict(
            "Bible 尚未确认，不能完成开书（请先通过第二步）",
            details={"project_id": project_id},
        )

    passed_contract = payload.get("contract")
    contract_data = (
        passed_contract
        if isinstance(passed_contract, dict)
        else (passed_contract.model_dump(mode="json") if passed_contract else None)
    )

    # 契约**只编译一次**，编译点是第 5 步（`/contract/v2/compile-baseline`）。
    # 这里优先接手作者确认过的那一份，其次接手库里已落的那一份，都拿不到才编译。
    #
    # 以前这里只认旧 StoryContractV2 形状（`contract_version == "2.0"` 或
    # `timeline_guards`），而现行八类约束文档的版本号是 `"1.0"`——于是页面传进来
    # 的那份被当成「不是契约」，落到下面又编译一遍。作者在第 5 步等了两分钟，
    # 点「确认并建书」再等两分钟，还可能拿到一份内容不同的契约。
    if contract_data and contract_document_service.is_contract_document(contract_data):
        structural = _adopt_compiled_contract(contract_data)
    else:
        stored_contract = await contract_document_service.get_contract_document(
            session, project_id
        )
        wb_contract = (
            stored_contract.document.model_dump(mode="json")
            if hasattr(stored_contract.document, "model_dump")
            else (
                stored_contract.document
                if isinstance(stored_contract.document, dict)
                else None
            )
        )
        if wb_contract and contract_document_service.is_contract_document(wb_contract):
            structural = _adopt_compiled_contract(wb_contract)
        else:
            structural = await contract_constitution.compile_contract(
                session, project_id, contract_type="structural", persist=False, user_id=user_id
            )
    payload = {**payload}
    # 建书事务会把这两列写回 `projects`，两列都带外键：空串过不去。
    payload["genre_primary"] = await _resolve_genre_primary(
        session,
        project_id,
        requested=payload.get("genre_primary"),
        kernel=payload.get("kernel"),
    )
    payload["platform_id"] = await _resolve_platform_id(
        session, project_id, requested=payload.get("platform_id")
    )
    # 落库的契约**只用服务端这次编译的产物**，文档和条款一起取：
    # - 页面那份是「编译并预览」的结果，第 4 步没有任何作者编辑动作，它没有
    #   比这次编译多出任何信息；收下它反而会出现「作者看到的是 A，落库的是 B」；
    # - 更关键的是文档与条款必须是同一批规则的两种投影：条款带判定器（闸门查），
    #   文档带 source_refs（作者读）。一边用页面那份、一边用另行编译的条款，
    #   就会得到两份同名不同内容的契约——这是最难查的一类不一致。
    # 空契约仍由 `enforce_compiled` 在写库前拦下，不会静默通过。
    payload["contract"] = structural["contract"]
    payload["contract_clauses"] = structural["clauses"]
    payload["world_bible"] = payload.get("world_bible") or bible["document"]
    payload["characters"] = payload.get("characters") or _characters_from_bible(
        bible["document"]
    )
    payload["factions"] = payload.get("factions") or (
        bible["document"].get("factions") or []
    )

    request = OnboardingCompleteRequest.model_validate({**payload, "project_id": project_id})
    completed = await legacy_onboarding.complete_onboarding(session, user_id, request)

    # 开书完成后：Bible 已确认 → 登记它对 Contract / Planning 的依赖边。
    await provenance.record_bible_edges(
        session,
        project_id,
        bible_id=bible["id"],
        bible_version=bible["version"],
        targets=[
            ("story_contract", None, int((completed or {}).get("contract_version") or 1)),
            ("story_planning", None, 1),
        ],
    )
    await unknown.refresh(session, project_id)
    return {
        "step": "planning",
        **completed,
        "structural_contract": structural["contract"],
        "structural_problems": structural["problems"],
        "bible_version": bible["version"],
    }


async def contract_preview(
    session: AsyncSession,
    project_id: str,
    *,
    contract_type: str = "baseline",
) -> dict[str, Any]:
    """给开书页的「看看会生成什么约束」按钮用；不写库。"""
    return await contract_constitution.compile_contract(
        session, project_id, contract_type=contract_type, persist=False
    )


def _characters_from_bible(document: dict[str, Any]) -> list[dict[str, Any]]:
    """把 Bible 文档（兼容 v1 包装层与 NovelBibleV2 扁平层）的人物收成 `complete_onboarding` 认的形状。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in document.get("characters") or []:
        if not isinstance(raw, dict):
            continue
        identity = raw.get("identity")
        name = (
            identity.get("value")
            if isinstance(identity, dict)
            else identity if isinstance(identity, str) else raw.get("name")
        )
        name = str(name or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)

        # NovelBibleV2 使用 role_tier；旧结构使用 role / role.value。
        # 统一交给 normalize_character_role：它保证输出一定是 `character_role`
        # 枚举里的值——`mentor`/`foil`/`primary_support` 这些上游词汇直接写库会
        # 撞枚举，整次建书 500（详见 character_roles 模块的说明）。
        cid = str(raw.get("character_id") or raw.get("id") or "").strip()
        role_text = normalize_character_role(
            raw.get("role_tier") or raw.get("role"), character_id=cid
        )

        traits = (
            raw.get("stable_traits")
            or raw.get("persona_tags")
            or raw.get("traits")
            or []
        )
        if not isinstance(traits, list):
            traits = [str(traits)] if traits else []

        out.append(
            {
                "character_id": cid,
                "name": name,
                "role": role_text,
                "role_tier": str(raw.get("role_tier") or role_text),
                "core_desire": str(raw.get("baseline_goal") or raw.get("core_desire") or ""),
                "core_fear": str(raw.get("core_fear") or ""),
                "flaw": str(raw.get("flaw") or raw.get("personality") or ""),
                "traits": [str(t) for t in traits if str(t).strip()],
                "speech_style": str(raw.get("speech_style") or ""),
            }
        )
    return out
