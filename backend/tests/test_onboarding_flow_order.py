"""开书流程的顺序契约（设计文档 §4.1 六步）。

这一组测试钉的是**顺序**，不是单个接口的返回值：

1. 第 1 步先落「主角最小人物行」——因为第 2 步内核的 `protagonist_id` 是必填 UUID；
2. 第 2 步提炼内核**不看圣经**（圣经是第 3 步按内核生成的）；
3. 第 3 步的圣经 prompt 必须带着内核约束；
4. 第 6 步的 Genesis 幂等，且不允许在立项中的书上生成；
5. 建书时复用第 1 步那一行，而不是再插一个同名主角。

以前这五条全是反的：内核从 bible 里取主角与能力体系，角色要到建书才落库。
测试写成这样，是因为「顺序」一旦回退，接口层面每个请求仍然都是 200。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services import onboarding as onboarding_service

IDEA = "钟楼每夜重置时间，守夜人靠停摆的怀表找回妹妹"


def _kernel() -> dict:
    """一份能通过确认门槛的纯值内核（§6.1）。"""
    return {
        "kernel_version": "1.0",
        "lifecycle_status": "draft",
        "story_identity": {
            "title": "停摆怀表",
            "primary_genre": "末世",
            "secondary_genres": ["悬疑"],
            "narrative_tone": ["冷峻"],
            "tone_execution": "情绪越重句子越短，用钟声切断回忆。",
        },
        "story_premise": "守夜人想用停摆的怀表找回妹妹，钟楼每夜把时间拨回原点。",
        "protagonist_core": {
            "role": "钟楼守夜人",
            "temperament": "沉默、执拗，把恐惧压成一句短话",
            "primary_goal": "找回妹妹",
            "core_motivation": "不肯接受妹妹已死",
            "stakes": "失败则连妹妹的名字都记不起",
        },
        "central_conflict": "守夜人 vs 维持循环的钟楼。",
        "dramatic_question": "妹妹为什么死在第一轮之前？",
        "narrative_engine": {
            "core_mechanism": "每轮循环他都差一步救下她。",
            "progression_mechanism": "他的记忆每轮少一点。",
            "escalation_mechanism": "能改写的结果越来越少。",
        },
        "commercial_positioning": {
            "platform_fit": "强钩子开篇，每章一次可验证的翻盘。",
            "target_audience": "喜欢规则解谜与亲情线的读者。",
            "selling_points": ["时间循环规则可推理", "每轮翻盘都有代价"],
            "execution_risks": ["循环机制疲劳"],
        },
        "reader_promise": {
            "core_experience": "看一个人用有限的十二小时反复试错。",
            "emotional_arc": "明知不可为仍要试的执拗，到学会告别。",
            "core_payoffs": [
                {
                    "payoff": "信息差翻盘：靠上一轮记住的细节先手拿回主动。",
                    "category": "dramatic",
                },
                {
                    "payoff": "循环反杀：用规则本身的漏洞反制维持循环的人。",
                    "category": "genre",
                },
            ],
        },
        "ending_direction": "主角学会与妹妹的死相处，但代价是承认循环是他自己选的。",
        "creative_boundaries": {
            "must_preserve": ["妹妹始终不知道自己在循环里"],
            "must_avoid": [],
        },
        "pending_decisions": [],
    }


async def _draft(client) -> str:
    res = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": IDEA, "step": 1, "drafts": {}},
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


@pytest.mark.asyncio
async def test_step1_persists_a_minimal_protagonist_row(client, session_factory):
    pid = await _draft(client)

    first = await client.post(
        f"/api/projects/{pid}/setup/protagonist",
        json={"name": "陈默", "positioning": "能听见钟声里的死亡预告"},
    )
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["role"] == "protagonist"
    assert body["positioning"] == "能听见钟声里的死亡预告"

    # 幂等：重试/StrictMode 双挂载不能长出第二个主角
    again = await client.post(
        f"/api/projects/{pid}/setup/protagonist",
        json={"name": "陈默", "positioning": "能听见钟声里的死亡预告"},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == body["id"]

    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT id, name, role, core_desire FROM characters "
                    "WHERE project_id = :pid"
                ),
                {"pid": pid},
            )
        ).mappings().all()
        project = (
            await session.execute(
                text("SELECT protagonist_id FROM projects WHERE id = :pid"),
                {"pid": pid},
            )
        ).mappings().one()

    assert len(rows) == 1
    assert rows[0]["role"] == "protagonist"
    assert rows[0]["core_desire"] == "能听见钟声里的死亡预告"
    # 第 2 步的内核就靠这一列指向主角，§6.1 的必填字段才算成立
    assert str(project["protagonist_id"]) == str(rows[0]["id"])


@pytest.mark.asyncio
async def test_kernel_proposal_works_before_the_bible_exists(client, session_factory):
    pid = await _draft(client)
    await client.post(
        f"/api/projects/{pid}/setup/protagonist",
        json={"name": "陈默", "positioning": "能听见钟声里的死亡预告"},
    )

    res = await client.post(
        f"/api/projects/{pid}/kernel/propose",
        json={
            "original_idea": IDEA,
            "user_preferences": {"genre_primary": "suspense", "platform_id": "fanqie"},
            "user_constraints": "",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    kernel = body["kernel"]
    # 标题未指定时自动推演生成且不含冒号，所有字段均被推演填充
    assert kernel["story_premise"] == IDEA
    assert kernel["lifecycle_status"] == "draft"
    assert kernel["story_identity"]["title"]
    assert "：" not in kernel["story_identity"]["title"] and ":" not in kernel["story_identity"]["title"]

    async with session_factory() as session:
        # v3 之后 Bible 的唯一真相是 `bibles` + 9 张实体表；`world_bibles` 已在
        # 0037 下线，继续查它会得到「relation does not exist」而不是 0 行。
        bible = (
            await session.execute(
                text("SELECT count(*) AS c FROM bibles WHERE project_id = :pid"),
                {"pid": pid},
            )
        ).mappings().one()
    assert int(bible["c"]) == 0, "定内核这一步不该已经存在圣经"


@pytest.mark.asyncio
async def test_bible_prompt_carries_the_kernel(monkeypatch):
    seen: list[str] = []

    async def fake_attempt(messages, **_kwargs):
        seen.append("\n".join(m["content"] for m in messages))
        from app.services.model_gateway import GatewayResponse

        return GatewayResponse(
            content="",
            parsed_json=None,
            node="onboarding",
            provider="fake",
            model="stub",
            latency_ms=1,
        )

    monkeypatch.setattr(onboarding_service, "_bible_attempt", fake_attempt)
    kernel = _kernel()
    await onboarding_service.generate_world_bible(  # type: ignore[arg-type]
        None,
        "雾港试作",
        IDEA,
        "suspense",
        "fanqie",
        kernel=kernel,
    )
    assert seen, "prompt 没有被捕获"
    prompt = seen[0]
    assert "Kernel 约束" in prompt
    assert kernel["story_premise"] in prompt
    assert kernel["central_conflict"] in prompt


@pytest.mark.asyncio
async def test_genesis_is_idempotent_and_refuses_a_planning_draft(
    client, project, session_factory
):
    pid = project["project"]["id"]

    first = await client.post(f"/api/projects/{pid}/genesis")
    assert first.status_code in (200, 201), first.text
    checksum = first.json()["checksum"]
    assert checksum

    second = await client.post(f"/api/projects/{pid}/genesis")
    assert second.status_code in (200, 201), second.text
    assert second.json()["checksum"] == checksum

    async with session_factory() as session:
        count = (
            await session.execute(
                text(
                    "SELECT count(*) AS c FROM state_snapshots "
                    "WHERE project_id = :pid AND kind = 'initial'"
                ),
                {"pid": pid},
            )
        ).mappings().one()
    assert int(count["c"]) == 1, "Genesis 每项目只能有一份"

    # 立项中的书还没有圣经/契约/规划，写出来的会是一个空世界的原点
    draft = await _draft(client)
    refused = await client.post(f"/api/projects/{draft}/genesis")
    assert refused.status_code == 422, refused.text


@pytest.mark.asyncio
async def test_complete_reuses_the_step1_protagonist_row(client, session_factory):
    pid = await _draft(client)
    protagonist = await client.post(
        f"/api/projects/{pid}/setup/protagonist",
        json={"name": "陈默", "positioning": "能听见钟声里的死亡预告"},
    )
    protagonist_id = protagonist.json()["id"]

    # 书名由作者确认，不由内核阶段生成。
    title = "死亡预告"
    bible = (
        await client.post(
            "/api/onboarding/generate-bible",
            json={
                "title": title,
                "seed_idea": IDEA,
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "protagonist_name": "陈默",
                "kernel": _kernel(),
            },
        )
    ).json()
    # 圣经里主角的名字与第 1 步一致：建书必须更新那一行，不是再插一行
    for char in bible["characters"]:
        if char.get("role") == "protagonist":
            char["name"] = "陈默"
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

    complete = await client.post(
        "/api/onboarding/complete",
        json={
            "title": title,
            "seed_idea": IDEA,
            "genre_primary": "suspense",
            "platform_id": "fanqie",
            "world_bible": bible,
            "characters": bible["characters"],
            "factions": bible["factions"],
            "plan": plan,
            "project_id": pid,
            "kernel": _kernel(),
        },
    )
    assert complete.status_code == 200, complete.text

    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT id, role, core_desire FROM characters "
                    "WHERE project_id = :pid AND name = '陈默'"
                ),
                {"pid": pid},
            )
        ).mappings().all()
        project = (
            await session.execute(
                text("SELECT protagonist_id FROM projects WHERE id = :pid"),
                {"pid": pid},
            )
        ).mappings().one()

    assert len(rows) == 1, "第 1 步那一行应该被补全，而不是复制出第二个同名主角"
    assert str(rows[0]["id"]) == protagonist_id
    assert rows[0]["role"] == "protagonist"
    # 圣经把人设补上了，一句话定位被真实欲望覆盖
    assert rows[0]["core_desire"] != "能听见钟声里的死亡预告"
    assert str(project["protagonist_id"]) == protagonist_id


@pytest.mark.asyncio
async def test_kernel_draft_saved_only_in_the_envelope_is_not_done(client):
    """生成后刷新再点「下一步」不能绕过审计。

    模型的提案只写文档信封（`project_document_versions`），不写
    `projects.kernel`；此时 `current_kernel` 看到的列仍是空的。若把「空列」
    读成 confirmed，开书页会认为第 2 步已通过，把作者直接放进 Bible 页。
    """
    pid = await _draft(client)

    saved = await client.put(
        f"/api/projects/{pid}/docs/kernel/draft",
        json={"data": _kernel()},
    )
    assert saved.status_code == 200, saved.text

    response = await client.get(f"/api/projects/{pid}/architecture/onboarding")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["steps"]["kernel"]["done"] is False
    assert body["steps"]["kernel"]["status"] == "draft"
    assert body["next_step"] == "kernel"


@pytest.mark.asyncio
async def test_new_kernel_draft_after_confirmation_requires_reaudit(client, project):
    """确认过内核之后再生成草稿，也要重新走审计。

    前端「重新提炼」只重置文档信封里的工作版本，`projects.kernel` 仍是上一版
    已确认内容。只看列会把新草稿当成已确认，作者刷新后又能直接进下一步。
    """
    pid = project["project"]["id"]
    base = f"/api/projects/{pid}/architecture"

    confirmed = await client.post(
        f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()}
    )
    assert confirmed.status_code == 200, confirmed.text

    draft = _kernel()
    draft["story_premise"] = "守夜人发现妹妹其实是被自己留在循环里的。"
    saved = await client.put(
        f"/api/projects/{pid}/docs/kernel/draft",
        json={"data": draft},
    )
    assert saved.status_code == 200, saved.text

    state = (await client.get(f"{base}/onboarding")).json()
    assert state["steps"]["kernel"]["done"] is False
    assert state["steps"]["kernel"]["status"] == "draft"
    assert state["next_step"] == "kernel"
