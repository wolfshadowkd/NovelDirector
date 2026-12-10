"""故事内核：身份层与「内核 → 契约」派生。

字段按《产品系统设计文档 v2.0》§6.1。这里守三条容易写歪的边界：

1. **派生出来的条款必须真的能被判定**。给叙事引擎挂个 hard 标签很好看，
   但没有任何判定器，闸门会把它判成「判不了」——作者以为有硬规则在管，
   实际一条都拦不住。所以 soft 就是 soft，规则键只能指向已注册的判定器。
2. **内核存在 projects 行上，历史在 project_snapshots**。草稿原地改不升版，
   确认才 +1 并存快照；「列里的内容 ≠ 第 kernel_version 版快照」就是有草稿。
3. **文档是纯值的**。唯一的状态是文档级 `lifecycle_status`，由应用层在保存与
   确认时写；模型与客户端都不能自称「已确认」。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.core.errors import HardValidationFailed, VersionConflict
from app.db.session import fetch_one
from app.schemas.kernel import StoryKernelV1_0
from app.services import contract as contract_service
from app.services import kernel as kernel_service

USER = "00000000-0000-0000-0000-000000000001"


def _field(value, status="confirmed", source="user_input"):
    """旧文档的三段式字段。只用于验证读取侧的向后兼容。"""
    return {"value": value, "status": status, "source": source}


def _kernel(**over):
    kernel = kernel_service.blank_kernel()
    kernel["story_identity"] = {
        "title": "急救钟楼",
        "primary_genre": "末世",
        "secondary_genres": ["时间循环"],
        "narrative_mechanisms": ["时间回溯"],
        "narrative_tone": ["冷峻"],
    }
    kernel["story_premise"] = (
        "急诊医生困在每夜重置的医院里，想救回死在第一轮的妹妹。"
    )
    kernel["protagonist_core"] = {
        "role": "急诊医生",
        "primary_goal": "救回妹妹",
        "core_motivation": "不能接受妹妹的死",
        "stakes": "失败则忘记妹妹，成功则失去所有记忆",
    }
    kernel["central_conflict"] = "他要救人，钟楼每夜抹掉他救过的人的记忆。"
    kernel["dramatic_question"] = "为什么只有妹妹的死无法改写？"
    kernel["narrative_engine"] = {
        "core_mechanism": "每轮循环他都差一步救下妹妹。",
        "progression_mechanism": "上一轮的线索会消失，只能靠记忆带领。",
        "escalation_mechanism": "循环次数越少，他能带过夜的东西越少。",
    }
    kernel["reader_promise"] = {
        "core_experience": "每章揭开一条时间规则，并给出一次可验证的翻盘。",
        "emotional_experience": "明知救不回仍然要试的执拗，到接受失去的释然。",
    }
    kernel["core_payoffs"] = [
        {
            "payoff_id": "p1",
            "payoff": "信息差碾压：先一步知道规则，靠预判拿回主动。",
            "category": "plot",
            "reader_expectation": "期待看到主角凭借时间差反杀",
            "completion_criteria": ["主角提前布局化解杀招"],
        },
        {
            "payoff_id": "p2",
            "payoff": "绝境翻盘：每轮绝境在同一章内给出翻盘动作与代价。",
            "category": "emotional",
            "reader_expectation": "期待看到绝境下的逆转",
            "completion_criteria": ["完成绝境反转", "付出相应代价"],
        },
    ]
    kernel["resolution_direction"] = "打破时间循环核心锚点"
    kernel["ending_direction"] = "从救人到接受死亡。"
    kernel["creative_boundaries"] = {
        "must_preserve": ["妹妹始终不知道自己在循环里"],
        "must_avoid": ["主角靠系统外挂解决问题"],
    }
    kernel["open_questions"] = [
        {
            "question_id": "q1",
            "question": "钟楼为什么只对妹妹的死失效？",
            "importance": "high",
            "reason": "决定循环规则最终怎么解释。",
            "related_fields": ["narrative_engine.core_mechanism"],
        }
    ]
    kernel.update(over)
    return kernel


async def _protagonist(session, project_id: str) -> str:
    """建一个最小人物行。§2.1 第 1 步就是这样落主角的：只给 name + role。

    必须显式提交：`projects.protagonist_id` 上有复合外键，别的连接看不到
    未提交的人物行，写内核时会直接撞 fk_projects_protagonist。
    """
    row = await fetch_one(
        session,
        "INSERT INTO characters (project_id, name, role) "
        "VALUES (:pid, '林澈', 'protagonist') RETURNING id",
        pid=project_id,
    )
    await session.commit()
    return str(row["id"])


def _as_obj(value):
    return json.loads(value) if isinstance(value, str) else value


# ---------------------------------------------------------------------------
# 结构：纯值文档与 Pydantic 模型必须一致
# ---------------------------------------------------------------------------
def test_blank_kernel_matches_the_pydantic_model():
    """`blank_kernel()` 的键集合必须等于确认模型的字段集合。

    模型是「确认」这一刻的唯一结构定义；骨架多一个键、模型少一个键，模型会按
    一套写、校验按另一套判，两边永远对不上。
    """
    assert set(kernel_service.blank_kernel()) == set(StoryKernelV1_0.model_fields)


def test_blank_kernel_cannot_be_confirmed():
    """空骨架是合法草稿，但过不了确认门槛（基调、回报、边界都还是空）。"""
    problems = kernel_service.validate_confirmed(kernel_service.blank_kernel())
    fields = {problem["field"] for problem in problems}
    assert "story_identity.narrative_tone" in fields
    assert "core_payoffs" in fields
    assert "creative_boundaries.must_preserve" in fields


# ---------------------------------------------------------------------------
# 派生：纯函数 + 不空转
# ---------------------------------------------------------------------------
def test_derived_clauses_never_bind_the_same_rule_twice():
    """同一条规则绑两次 = 闸门对同一条违规报两遍。"""
    clauses = kernel_service.derive_clauses(_kernel())
    keys = kernel_service.derived_rule_keys(clauses)
    assert len(keys) == len(set(keys)), f"重复绑定：{keys}"


def test_every_hard_or_structural_clause_has_a_real_evaluator():
    """hard/structural 绑不到判定器，就是一条永远拦不住的「硬规则」。"""
    clauses = kernel_service.derive_clauses(_kernel())
    for clause in clauses:
        if clause["layer"] in (contract_service.HARD, contract_service.STRUCTURAL):
            key = contract_service.evaluator_key(clause)
            assert key in contract_service.RULE_REGISTRY, (
                f"{clause['id']} 绑了未注册的判定器 {clause['judge']}"
            )


def test_identity_clauses_stay_soft_and_unjudged():
    """冲突/引擎/承诺/定位/回报/边界没有判定器，只能当软条款——不能冒充硬规则。"""
    clauses = kernel_service.derive_clauses(_kernel())
    identity = [
        c for c in clauses if c["id"].startswith("kernel.") and c["layer"] == "soft"
    ]
    # 前提 + 主角 + 冲突 + 悬念 + 引擎 + 承诺 + 作品名 + 题材 + 两个回报
    assert len(identity) == 10
    for clause in identity:
        assert contract_service.evaluator_key(clause) is None


def test_derive_is_pure():
    """同样的内核必须推出同样的条款，否则「契约从哪来」不可复现。"""
    first = kernel_service.derive_clauses(_kernel())
    second = kernel_service.derive_clauses(json.loads(json.dumps(_kernel())))
    assert first == second


def test_derive_carries_the_kernel_text_into_clauses():
    clauses = kernel_service.derive_clauses(_kernel())
    joined = " ".join(c["content"] for c in clauses)
    assert "每轮循环他都差一步" in joined
    assert "信息差碾压" in joined


def test_derive_includes_the_platform_invariants():
    """派生结果就是**整套**契约；调用方不要再叠一份 default_clauses。"""
    derived = {c["id"] for c in kernel_service.derive_clauses(_kernel())}
    defaults = {c["id"] for c in contract_service.default_clauses()}
    assert defaults <= derived


def test_ending_direction_is_a_direction_not_an_ending():
    """结局方向只进 preference 层的一条方向提示，不预设具体结局。

    Plan 靠它做叙事引力：知道该往哪儿收束；但「谁死谁活、最后一章什么场面」
    仍然由 Plan 自己安排——所以这里派生的是 preference，不是任何章节级硬规则。
    """
    kernel = _kernel()
    kernel["ending_direction"] = "向「接受失去」收束"
    clauses = {c["id"]: c for c in kernel_service.derive_clauses(kernel)}
    ending = clauses["kernel.ending"]
    assert ending["layer"] == contract_service.PREFERENCE
    assert ending["judge"] == contract_service.JUDGE_NONE
    assert "向「接受失去」收束" in ending["content"]

    # 还没定方向时不派生：没想好的方向不该变成一条契约。
    kernel["ending_direction"] = None
    assert "kernel.ending" not in {
        c["id"] for c in kernel_service.derive_clauses(kernel)
    }


# ---------------------------------------------------------------------------
# 规整：任意来源的文档 → 纯值结构 + 问题清单
# ---------------------------------------------------------------------------
def test_normalize_reports_missing_fields_instead_of_raising():
    kernel, problems = kernel_service.normalize_kernel({})
    fields = {p["field"] for p in problems}
    assert kernel["story_premise"] == ""
    assert kernel["lifecycle_status"] == "draft"
    assert "core_payoffs" in fields
    assert "story_premise" in fields


def test_normalize_converts_a_legacy_wrapped_kernel():
    """旧文档（三段式 / 顶层 core_payoffs / emotional_experience）能读出来。

    读路径不要求数据先迁移完：值能读就读出来，读不出来就留空，不因为换了
    结构丢掉作者写过的话。
    """
    old = {
        "story_identity": {
            "title": _field("旧书"),
            "primary_genre": _field("末世"),
            "narrative_tone": [_field("冷峻")],
            "tone_execution": _field("短句压情绪。"),
        },
        "story_premise": _field("旧前提"),
        "reader_promise": {
            "core_experience": _field("体验"),
            "emotional_experience": _field("旧情感"),
        },
        "core_payoffs": [
            {"payoff": _field("信息差"), "category": "dramatic"},
        ],
        "resolution_direction": _field("旧方向"),
        "open_questions": [
            {
                "question_id": "q_clock",
                "question": "钟楼为什么只对妹妹的死失效？",
                "importance": "high",
                "reason": "决定循环规则最终怎么解释。",
                "status": "unresolved",
            }
        ],
    }
    kernel, _ = kernel_service.normalize_kernel(old)
    assert kernel["story_identity"]["title"] == "旧书"
    assert kernel["story_premise"] == "旧前提"
    assert kernel["reader_promise"]["emotional_experience"] == "旧情感"
    assert kernel["core_payoffs"][0]["payoff"] == "信息差"
    assert kernel["resolution_direction"] == "旧方向"
    assert len(kernel["open_questions"]) >= 1


def test_narrative_mechanisms_keep_a_full_sentence():
    """特殊叙事机制是一句结构说明，不能按 20 字标签上限截成「…」。"""
    mechanism = "双线交替叙事：现实线与回忆线每三章交汇一次，交汇点揭示一条旧案线索"
    kernel, _ = kernel_service.normalize_kernel(
        {"story_identity": {"narrative_mechanisms": [mechanism]}}
    )
    assert kernel["story_identity"]["narrative_mechanisms"] == [mechanism]
    assert "…" not in kernel["story_identity"]["narrative_mechanisms"][0]


def test_short_labels_still_use_the_label_limit():
    """放宽机制不等于放宽标签：题材、基调仍是短标签。"""
    long_genre = "一个非常非常长的题材标签用来确认短标签上限仍然生效并截断"
    kernel, _ = kernel_service.normalize_kernel(
        {"story_identity": {"secondary_genres": [long_genre]}}
    )
    genre = kernel["story_identity"]["secondary_genres"][0]
    assert genre.endswith("…")
    assert len(genre) <= kernel_service.LABEL_LIMIT


def test_legacy_rejected_fields_do_not_reach_the_contract():
    """旧文档里被作者否决的内容不能变成条款。"""
    kernel = _kernel()
    kernel["story_premise"] = _field("被否掉的前提", "rejected")
    kernel["central_conflict"] = _field("被否掉的冲突", "rejected")
    kernel["core_payoffs"][0]["payoff"] = _field(
        "信息差碾压", "rejected"
    )
    kernel["creative_boundaries"]["must_avoid"] = [
        _field("主角靠系统外挂解决问题", "rejected")
    ]
    clauses = {c["id"]: c for c in kernel_service.derive_clauses(kernel)}
    assert "kernel.premise" not in clauses
    assert "kernel.conflict" not in clauses
    joined = " ".join(c["content"] for c in clauses.values())
    assert "信息差碾压" not in joined
    assert "主角靠系统外挂解决问题" not in joined
    # 没被否决的那条回报照常派生。
    assert "kernel.payoff.p2" in clauses


def test_payoff_without_text_is_dropped_not_invented():
    """没有正文的回报整条丢掉，只报「至少写一条」，不替作者编内容。"""
    kernel = _kernel()
    kernel["core_payoffs"] = [
        {"payoff": "", "category": "plot"},
    ]
    normalized, problems = kernel_service.normalize_kernel(kernel)
    assert normalized["core_payoffs"] == []
    messages = [
        p["message"]
        for p in problems
        if p["field"] == "core_payoffs"
    ]
    assert any("至少" in message for message in messages)


def test_pending_decisions_only_track_fields_that_are_still_open():
    """`pending_decisions` 兼容转为 `open_questions`：留白必须登记，有值就过期。"""
    kernel = _kernel()
    kernel["ending_direction"] = None
    kernel["pending_decisions"] = [
        {"field": "title", "reason": "书名已经有值了，这条应该丢掉"},
        {"field": "ending_direction", "reason": "还没定结局方向"},
        {"field": "not_a_field", "reason": "不存在的字段"},
    ]
    normalized, _ = kernel_service.normalize_kernel(kernel)
    decisions = {
        q["related_fields"][0]: q["reason"]
        for q in normalized["open_questions"]
        if q.get("related_fields")
    }
    assert "title" not in decisions
    assert "not_a_field" not in decisions
    assert decisions["ending_direction"] == "还没定结局方向"

    # 留白却没登记时，服务端补一条标准理由，不编内容。
    auto, _ = kernel_service.normalize_kernel(
        {**_kernel(), "ending_direction": None, "pending_decisions": []}
    )
    assert any(
        "ending_direction" in q.get("related_fields", [])
        for q in auto["open_questions"]
    )


def test_blank_far_end_decisions_are_legal_and_ask_a_readable_question():
    """破局方向与结局走向可以留空，但必须登记成人能看懂的问题。

    2026-12-10 定策：这两个字段决定全书的远端，模型推不出来时不该硬编。
    留空后由 `open_questions` 记录「为什么还没定」，架构阶段会连同 Kernel 一起
    读到它。问题文案不能直接暴露字段键，否则作者看到的是「如何确定
    ending_direction？」这种英文标识符。
    """
    normalized, problems = kernel_service.normalize_kernel(
        {
            **_kernel(),
            "resolution_direction": None,
            "ending_direction": None,
            "open_questions": [],
            "pending_decisions": [],
        }
    )

    fields = {problem["field"] for problem in problems}
    assert "resolution_direction" not in fields
    assert "ending_direction" not in fields

    questions = {
        q["related_fields"][0]: q["question"]
        for q in normalized["open_questions"]
        if q.get("related_fields")
    }
    assert questions["ending_direction"] == "如何确定全书的结局走向？"
    assert questions["resolution_direction"] == "如何确定核心矛盾的破局方向？"


def test_placeholder_words_collapse_to_blank_instead_of_becoming_content():
    """模型把「未定」当答案时，要当成留空处理，而不是存成一句没约束的结论。"""
    normalized, _ = kernel_service.normalize_kernel(
        {
            **_kernel(),
            "resolution_direction": "未定",
            "ending_direction": "待补充",
            "open_questions": [],
            "pending_decisions": [],
        }
    )

    assert normalized["resolution_direction"] is None
    assert normalized["ending_direction"] is None
    open_fields = {
        q["related_fields"][0]
        for q in normalized["open_questions"]
        if q.get("related_fields")
    }
    assert {"resolution_direction", "ending_direction"} <= open_fields


# ---------------------------------------------------------------------------
# 落库：草稿不升版，确认才 +1 并存快照
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_saving_a_draft_twice_does_not_bump_the_version(project, session_factory):
    """草稿原地改：保存两次不该变成两个版本，也不该写出快照。

    快照是「作者确认过的身份」的版本事实。每敲一次保存就存一份，版本历史
    会变成输入历史，之后按版本号解释「当时为什么这样写」就无从谈起。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        first = await kernel_service.save_kernel(
            session, pid, _kernel(), source="author"
        )
        second = await kernel_service.save_kernel(
            session,
            pid,
            _kernel(story_premise="改过的一句话前提"),
            source="author",
        )
        versions = await kernel_service.kernel_versions(session, pid)
        current = await kernel_service.current_kernel(session, pid)

    assert first["kernel"]["version"] == second["kernel"]["version"] == 0
    assert versions == []
    assert current["kernel"]["story_premise"] == "改过的一句话前提"
    assert current["kernel"]["lifecycle_status"] == "draft"
    assert current["has_draft"] is True


@pytest.mark.asyncio
async def test_lifecycle_status_is_managed_by_the_app(project, session_factory):
    """客户端自称「已确认」不算数：没有确认动作就只能是草稿。"""
    pid = project["project"]["id"]
    kernel = _kernel()
    kernel["lifecycle_status"] = "confirmed"
    async with session_factory() as session:
        saved = await kernel_service.save_kernel(
            session, pid, kernel, source="author"
        )
        current = await kernel_service.current_kernel(session, pid)

    assert saved["kernel"]["lifecycle_status"] == "draft"
    assert current["kernel"]["lifecycle_status"] == "draft"


@pytest.mark.asyncio
async def test_kernel_is_stored_on_the_projects_row(project, session_factory):
    """§6.1：当前内核就在 projects 的 Kernel 列里，读它不聚合任何表。

    同时钉住 `story_kernels` 专表已经下线——它和 projects 列是同一件事的
    两份记录，留着迟早对不上。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        who = await _protagonist(session, pid)
        await kernel_service.save_kernel(
            session, pid, _kernel(), source="author", protagonist_id=who
        )
        result = await session.execute(
            text(
                "SELECT kernel, kernel_version, protagonist_id "
                "FROM projects WHERE id = :pid"
            ),
            {"pid": pid},
        )
        stored = result.mappings().one()
        legacy = await session.scalar(text("SELECT to_regclass('public.story_kernels')"))

    assert stored["kernel"]["story_premise"] == _kernel()["story_premise"]
    assert stored["kernel"]["story_identity"] == _kernel()["story_identity"]
    # 草稿不升版
    assert int(stored["kernel_version"]) == 0
    assert str(stored["protagonist_id"]) == who
    assert legacy is None


@pytest.mark.asyncio
async def test_confirm_kernel_writes_a_snapshot_and_a_contract_version(
    project, session_factory
):
    pid = project["project"]["id"]
    async with session_factory() as session:
        who = await _protagonist(session, pid)
        before = await session.scalar(
            text("SELECT contract_version FROM projects WHERE id = :pid"),
            {"pid": pid},
        )
        await kernel_service.save_kernel(
            session, pid, _kernel(), source="author", protagonist_id=who
        )
        result = await kernel_service.confirm_kernel(
            session, pid, version=0, user_id=USER
        )
        after = await session.scalar(
            text("SELECT contract_version FROM projects WHERE id = :pid"),
            {"pid": pid},
        )
        snapshots = await kernel_service.kernel_versions(session, pid)

    assert result["kernel"]["version"] == 1
    assert result["kernel"]["lifecycle_status"] == "confirmed"
    # 确认 = 版本 +1 且**必有**对应快照，不留空洞
    assert [s["version"] for s in snapshots] == [1]
    assert snapshots[0]["story_premise"] == _kernel()["story_premise"]
    assert int(after) == int(before) + 1

    clauses = _as_obj(result["contract"]["clauses"])
    assert any(c["id"].startswith("kernel.payoff.") for c in clauses)
    # 确认内核 = 同时确认尺子；规则级 status 必须跟着走，
    # 否则闸门会把每一条都判成「未确认 → 判不了」。
    assert all(c["status"] == "confirmed" for c in clauses)
    # 契约快照是引用式的：只存 rule_id / layer / content_hash，正文留在圣经里。
    async with session_factory() as session:
        snapshot = await session.scalar(
            text(
                "SELECT snapshot FROM project_snapshots "
                "WHERE project_id = :pid AND kind = 'contract' AND version = :v"
            ),
            {"pid": pid, "v": int(after)},
        )
    refs = _as_obj(snapshot)["rule_refs"]
    assert refs and all(set(ref) == {"rule_id", "layer", "content_hash"} for ref in refs)


@pytest.mark.asyncio
async def test_confirming_a_second_kernel_bumps_to_version_two(project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        who = await _protagonist(session, pid)
        await kernel_service.save_kernel(
            session, pid, _kernel(), source="author", protagonist_id=who
        )
        await kernel_service.confirm_kernel(session, pid, version=0, user_id=USER)

        await kernel_service.save_kernel(
            session,
            pid,
            _kernel(story_premise="第二版身份"),
            source="author",
        )
        second = await kernel_service.confirm_kernel(
            session, pid, version=1, user_id=USER
        )
        versions = await kernel_service.kernel_versions(session, pid)
        active = await kernel_service.active_kernel(session, pid)

    assert second["kernel"]["version"] == 2
    assert [v["version"] for v in versions] == [2, 1]
    assert active["story_premise"] == "第二版身份"


@pytest.mark.asyncio
async def test_confirming_with_a_stale_version_is_rejected(project, session_factory):
    """`version` 是乐观锁：拿旧界面上的版本号确认，必须 409 而不是覆盖。"""
    pid = project["project"]["id"]
    async with session_factory() as session:
        who = await _protagonist(session, pid)
        await kernel_service.save_kernel(
            session, pid, _kernel(), source="author", protagonist_id=who
        )
        await kernel_service.confirm_kernel(session, pid, version=0, user_id=USER)
        with pytest.raises(VersionConflict):
            await kernel_service.confirm_kernel(session, pid, version=0, user_id=USER)


@pytest.mark.asyncio
async def test_incomplete_kernel_cannot_be_confirmed(project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        await kernel_service.save_kernel(
            session, pid, {"story_premise": ""}, source="author"
        )
        with pytest.raises(HardValidationFailed):
            await kernel_service.confirm_kernel(session, pid, version=0, user_id=USER)
        # 失败不能留下半截：版本没前进，也没有快照
        versions = await kernel_service.kernel_versions(session, pid)
        current = await kernel_service.current_kernel(session, pid)

    assert versions == []
    assert current["version"] == 0


@pytest.mark.asyncio
async def test_protagonist_from_another_project_is_rejected(project, session_factory):
    """主角必须是**这本书**的人。

    projects.protagonist_id 上有复合外键兜底，但数据库拦下来是
    ForeignKeyViolationError → 接口 500，作者只看到「服务内部错误」。
    这一条钉住：它必须是一句能读懂的 422。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        other = await fetch_one(
            session,
            "INSERT INTO projects (user_id, title, seed_idea, genre_primary, platform_id) "
            "VALUES (:uid, '别的书', '另一个创意', 'suspense', 'fanqie') RETURNING id",
            uid=USER,
        )
        await session.commit()
        stranger = await _protagonist(session, str(other["id"]))
        with pytest.raises(HardValidationFailed) as caught:
            await kernel_service.save_kernel(
                session, pid, _kernel(), source="author", protagonist_id=stranger
            )

    assert caught.value.details["problems"][0]["field"] == "protagonist_id"


@pytest.mark.asyncio
async def test_derived_contract_actually_reaches_the_gate(project, session_factory):
    """确认内核后，闸门必须真的去跑内核派生出来的那三条判定器。

    只断言「契约里有这几条」不够：条款在库里、闸门却没读，是这一层最常见的
    静默失效。所以断言的是 `checked_rules` —— 闸门**实际执行过**的规则。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        who = await _protagonist(session, pid)
        await kernel_service.save_kernel(
            session, pid, _kernel(), source="author", protagonist_id=who
        )
        await kernel_service.confirm_kernel(session, pid, version=0, user_id=USER)
        gate = await contract_service.evaluate_gate(
            session, pid, project["chapter_id"], gate="G4-A"
        )
        active = await contract_service.active_contract(session, pid)

    checked = set(gate["checked_rules"])
    assert {"timeline.order", "knowledge.causality", "entities.exit"} <= checked

    active_ids = {c["id"] for c in _as_obj(active["clauses"])}
    assert "kernel.timeline_order" in active_ids
    assert "kernel.engine" in active_ids


# ---------------------------------------------------------------------------
# 开书：内核随建书一起落库，且**只**建一份契约
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_get_kernel_separates_content_from_confirmed_version(
    client, project, session_factory
):
    """GET /kernel 必须分开「当前内容」与「已确认版本」。

    前端据此决定提示什么：只改过没确认 → 「有未保存的修改」；确认过 →
    显示版本号。两者混成一个字段，作者就分不清看到的是自己的草稿还是
    已经生效的身份。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        who = await _protagonist(session, pid)

    await client.post(
        f"/api/projects/{pid}/kernel", json={"kernel": _kernel(), "protagonist_id": who}
    )
    body = (await client.get(f"/api/projects/{pid}/kernel")).json()
    assert body["confirmed"] is False
    assert body["version"] == 0
    assert body["has_draft"] is True
    assert body["active"] is None
    assert body["kernel"]["story_premise"] == _kernel()["story_premise"]
    assert body["kernel"]["lifecycle_status"] == "draft"

    confirmed = await client.post(f"/api/projects/{pid}/kernel/0/confirm")
    assert confirmed.status_code == 200, confirmed.text

    body = (await client.get(f"/api/projects/{pid}/kernel")).json()
    assert body["confirmed"] is True
    assert body["version"] == 1
    assert body["has_draft"] is False
    assert body["draft"] is None
    assert body["active"]["story_premise"] == _kernel()["story_premise"]
    assert body["kernel"]["lifecycle_status"] == "confirmed"
    assert [v["version"] for v in body["versions"]] == [1]


@pytest.mark.asyncio
async def test_onboarding_complete_materializes_kernel_and_one_contract(
    client, session_factory
):
    """建书时提交内核：内核行 + 派生契约 + 章节必须一起出现。

    这里同时钉住一个容易写错的地方——派生结果**已经包含**平台不变量，
    开书流程不能再单独插一份 `default_clauses`，否则会出现两个契约版本，
    闸门读最新那份，看起来没坏，但版本历史从此对不上。
    """
    # 原始创意直接进圣经：书名与主角姓名由作者自己写，不由生成步骤代替。
    title = "钟楼守夜人"
    bible = (
        await client.post(
            "/api/onboarding/generate-bible",
            json={
                "title": title,
                "seed_idea": "钟楼每夜重置时间，守夜人靠停摆的怀表找回妹妹",
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "protagonist_name": "林澈",
            },
        )
    ).json()
    plan = (
        await client.post(
            "/api/onboarding/generate-plan",
            json={
                "title": title,
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "world_bible": bible,
                "characters": bible["characters"],
            },
        )
    ).json()

    kernel = _kernel()
    complete = await client.post(
        "/api/onboarding/complete",
        json={
            "title": title,
            "seed_idea": "钟楼每夜重置时间，守夜人靠停摆的怀表找回妹妹",
            "genre_primary": "suspense",
            "platform_id": "fanqie",
            "world_bible": bible,
            "characters": bible["characters"],
            "factions": bible["factions"],
            "plan": plan,
            "kernel": kernel,
        },
    )
    assert complete.status_code == 200, complete.text
    project_id = complete.json()["project_id"]

    async with session_factory() as session:
        kernels = await kernel_service.kernel_versions(session, project_id)
        contract_versions = await contract_service.contract_versions(session, project_id)
        active = await contract_service.active_contract(session, project_id)

    assert len(kernels) == 1
    assert kernels[0]["version"] == 1
    assert kernels[0]["lifecycle_status"] == "confirmed"
    assert kernels[0]["story_premise"] == kernel["story_premise"]
    # §6.1 的 protagonist_id 必填：建书时用解析阶段的主角 id 回填
    assert kernels[0]["protagonist_id"] is not None
    # 一份契约，不是两份：建书只确认一次，所以只有一版快照
    assert [v["version"] for v in contract_versions] == [1]
    ids = {c["id"] for c in active["clauses"]}
    assert "kernel.timeline_order" in ids
    assert "kernel.engine" in ids


def test_clean_novel_title():
    assert kernel_service.clean_novel_title("《末世：我用手表回溯时间》") == "末世之我用手表回溯时间"
    assert kernel_service.clean_novel_title("末世：我在末世用手表回溯时间") == "我在末世用手表回溯时间"
    assert kernel_service.clean_novel_title("末日:时间回溯者") == "末日时间回溯者"
    assert kernel_service.clean_novel_title("“我在末世拯救死党”") == "我在末世拯救死党"
    assert kernel_service.clean_novel_title("末世：从零开始的时间循环") == "末世之从零开始的时间循环"
    assert kernel_service.clean_novel_title("") is None
    assert kernel_service.clean_novel_title(None) is None


def test_fallback_kernel_all_fields_populated_without_colon():
    k = kernel_service.fallback_kernel(original_idea="主角在末世捡到回溯时间的手表救朋友")
    # 标题不含冒号
    title = k["story_identity"]["title"]
    assert title and "：" not in title and ":" not in title
    # 关键字段均不为空
    assert k["story_premise"]
    assert k["story_identity"]["primary_genre"]
    assert len(k["story_identity"]["secondary_genres"]) > 0
    assert len(k["story_identity"]["narrative_mechanisms"]) > 0
    assert len(k["story_identity"]["narrative_tone"]) > 0
    assert k["protagonist_core"]["role"]
    assert k["protagonist_core"]["primary_goal"]
    assert k["protagonist_core"]["core_motivation"]
    assert k["protagonist_core"]["stakes"]
    assert k["central_conflict"]
    assert k["dramatic_question"]
    assert k["narrative_engine"]["core_mechanism"]
    assert k["narrative_engine"]["progression_mechanism"]
    assert k["narrative_engine"]["escalation_mechanism"]
    assert k["reader_promise"]["core_experience"]
    assert k["reader_promise"]["emotional_experience"]
    assert len(k["core_payoffs"]) >= 2
    assert k["resolution_direction"]
    assert k["ending_direction"]
    assert len(k["creative_boundaries"]["must_preserve"]) > 0
    assert len(k["creative_boundaries"]["must_avoid"]) > 0


def test_story_kernel_allows_manual_clearing():
    # 用户清空字段（空串、空列表、None）在规整与保存时不报错
    cleared = {
        "story_premise": "",
        "story_identity": {
            "title": None,
            "primary_genre": "",
            "secondary_genres": [],
            "narrative_mechanisms": [],
            "narrative_tone": [],
        },
        "protagonist_core": {
            "role": "",
            "primary_goal": "",
            "core_motivation": None,
            "stakes": None,
        },
        "central_conflict": None,
        "dramatic_question": None,
        "narrative_engine": {
            "core_mechanism": "",
            "progression_mechanism": "",
            "escalation_mechanism": "",
        },
        "reader_promise": {"core_experience": "", "emotional_experience": None},
        "core_payoffs": [],
        "resolution_direction": None,
        "ending_direction": None,
        "creative_boundaries": {"must_preserve": [], "must_avoid": []},
        "open_questions": [],
    }
    normalized, problems = kernel_service.normalize_kernel(cleared)
    assert normalized["story_identity"]["title"] is None
    assert normalized["story_premise"] == ""
    assert normalized["core_payoffs"] == []
