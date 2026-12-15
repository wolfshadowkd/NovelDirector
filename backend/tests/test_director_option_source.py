"""选项来源必须诚实。

`_option_specs()` 是模型不可用时的**降级路径**：文字是按当前状态套出来的
通用句，六维评分是固定值。它的 docstring 一直声称「落库时 source =
'rule_template'，UI 会打「规则选项」角标」，但代码从来没写过这个字段，
于是 `spec.get("source", "llm")` 把它兜成了 `llm`——

* 作者在界面上看到的是三个和模型选项长得一模一样的卡片，以为在选模型方案；
* 库里 94 条选项全是 `source='llm'`，降级率无法统计；
* 真实发生过：作者选了模板选项「向方锐交底」，提交后写进正典，
  并且因为 `knowledge.add` 的 to_value 是对象，脚本卡渲染成 `[object Object]`。

这两条测试把「标签」和「对象型 to_value 的形状」都钉住。
"""

from __future__ import annotations

import pytest

from app.services import director as director_service


def _minimal_state() -> dict:
    return {
        "characters": [
            {"id": "c1", "name": "林寻", "role": "protagonist", "status": "alive"},
            {"id": "c2", "name": "陈默", "role": "ally", "status": "alive"},
        ],
        "threads": [
            {"id": "t1", "name": "主线：找回陈默", "type": "main", "state": "active", "progress": 0.2}
        ],
        "foreshadows": [],
        "relationships": [{"id": "r1", "from_character": "c1", "to_character": "c2", "trust": 50}],
        "timeline": [{"story_time_sort": 1000}],
    }


def test_rule_template_specs_are_tagged_as_rule_template():
    specs = director_service._option_specs(
        _minimal_state(), {"chapter_no": 1, "title": "第32次死亡"}
    )
    assert specs, "降级路径至少要能产出选项，否则模型挂掉时界面是空的"
    for spec in specs:
        assert spec["source"] == "rule_template", spec.get("title")
        # 契约与 items 仍然要完整，否则提交阶段会炸。
        assert spec["items"]
        assert spec["action_contract"]


def test_rule_template_scores_are_marked_in_scores_too():
    """`scores.source` 早就是 rule_template，行级 source 必须与它一致。"""
    specs = director_service._option_specs(
        _minimal_state(), {"chapter_no": 1, "title": "第32次死亡"}
    )
    for spec in specs:
        assert spec["scores"]["source"] == spec["source"]


@pytest.mark.asyncio
async def test_fake_provider_options_carry_rule_template_source(client, project):
    """provider=fake 的选项来自规则模板：接口必须把 source 原样下发。

    真实模型拿不到可用选项时直接报错（见 `test_director_degrade_reason`），
    所以 `source='rule_template'` 只会出现在 fake provider 的模拟链路里。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = (
        await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/options",
            headers={"X-Idempotency-Key": "opt-source"},
        )
    ).json()

    assert "degraded" not in batch
    assert batch["options"]
    for option in batch["options"]:
        assert option["source"] == "rule_template", option["title"]


@pytest.mark.asyncio
async def test_template_option_cannot_be_committed_against_a_real_model(
    client, project
):
    """模板选项能看，但不能进正典。

    与 `finalize` 拒绝降级正文同一条原则：降级可以，不可逆的那一步必须拦住。
    否则一句「X 在第 N 章透露了一条关键信息」会变成故事事实，再被 Narrator
    的「只呈现 facts_to_present」规则逼着写进正文。
    """
    from app.core.model_config import model_config_manager

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = (
        await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/options",
            headers={"X-Idempotency-Key": "opt-block"},
        )
    ).json()
    option = batch["options"][0]

    # 生成时是 fake（模板路径），提交前切到「真实模型」以触发拦截。
    model_config_manager.update_config({"provider": "local"})
    try:
        res = await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/select",
            json={"option_id": option["id"]},
        )
    finally:
        model_config_manager.update_config({"provider": "fake"})

    assert res.status_code == 409, res.text
    assert res.json()["error"]["details"]["reason"] == "template_option_not_committable"

    # 状态没被写脏。
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    assert state["state_version"] == 0


@pytest.mark.asyncio
async def test_template_option_stays_committable_in_fake_mode(client, project):
    """模拟模式整条链路都是模拟的，不适用这条限制（否则离线演示走不动）。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = (
        await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/options",
            headers={"X-Idempotency-Key": "opt-fake-ok"},
        )
    ).json()

    res = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/select",
        json={"option_id": batch["options"][0]["id"]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["state_version"] == 1


@pytest.mark.asyncio
async def test_knowledge_fact_to_value_is_an_object_not_a_string(client, project):
    """`knowledge.add` 的 to_value 是对象——前端不能 String() 它。

    脚本卡直接 `String(to_value)` 会渲染成 `[object Object]`（线上已复现）。
    这里钉住形状：它必须是带 `fact` 字段的对象，前端才可能取出可读文本。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = (
        await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/options",
            headers={"X-Idempotency-Key": "opt-shape"},
        )
    ).json()

    growth = next((o for o in batch["options"] if o["type"] == "character_growth"), None)
    assert growth is not None
    knowledge_items = [
        item
        for item in growth["predicted_delta"]["items"]
        if item.get("entity_type") == "knowledge"
    ]
    assert knowledge_items, "角色成长选项必须落一条认知变化"
    for item in knowledge_items:
        value = item["to_value"]
        assert isinstance(value, dict), value
        assert isinstance(value.get("fact"), str) and value["fact"].strip()


@pytest.mark.asyncio
async def test_normalize_items_infers_missing_entity_id_and_drops_unresolvable():
    from app.services.director import _normalize_items
    from app.services.director_context import DirectorContext

    ctx = DirectorContext(
        protagonist_id="11111111-1111-1111-1111-111111111111",
        chapter_goal_id="22222222-2222-2222-2222-222222222222",
        main_thread_id="33333333-3333-3333-3333-333333333333",
        whitelist={
            "character": [{"id": "11111111-1111-1111-1111-111111111111", "label": "林越"}],
            "goal": [{"id": "22222222-2222-2222-2222-222222222222", "label": "第一章主线"}],
            "thread": [{"id": "33333333-3333-3333-3333-333333333333", "label": "核心危机"}],
        },
    )

    raw_items = [
        # 省略 entity_id 的角色情绪
        {
            "entity_type": "character",
            "field": "current_emotion",
            "to_value": {"label": "冷静"},
        },
        # 省略 entity_id 的目标进度
        {
            "entity_type": "goal",
            "field": "structural_progress",
            "to_value": 45,
        },
        # 省略 entity_id 的剧情线进度
        {
            "entity_type": "thread",
            "field": "progress",
            "to_value": 0.5,
        },
        # 无法推断且没有 entity_id 的孤儿持有物条目（应该被自动过滤）
        {
            "entity_type": "item_holding",
            "field": "lose",
            "to_value": 1,
        },
    ]

    normalized = _normalize_items(raw_items, ctx)
    assert normalized is not None
    assert len(normalized) == 3

    assert normalized[0]["entity_type"] == "character"
    assert normalized[0]["entity_id"] == "11111111-1111-1111-1111-111111111111"

    assert normalized[1]["entity_type"] == "goal"
    assert normalized[1]["entity_id"] == "22222222-2222-2222-2222-222222222222"

    assert normalized[2]["entity_type"] == "thread"
    assert normalized[2]["entity_id"] == "33333333-3333-3333-3333-333333333333"


@pytest.mark.asyncio
async def test_select_option_with_missing_entity_id_succeeds(client, project, session_factory):
    """验证历史遗留/模型缺少 entity_id 的选项在用户点击时能够成功提交，不抛 422。"""
    import uuid

    from app.db.session import execute
    from app.services.common import json_dumps

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    sid = session["id"]

    opt_id = str(uuid.uuid4())
    # 模拟一个存量选项，其中 character.current_emotion 缺少 entity_id
    predicted_delta = {
        "chapter_id": cid,
        "summary": "自动补全主角测试",
        "items": [
            {
                "seq": 1,
                "entity_type": "character",
                "entity_id": None,
                "field": "current_emotion",
                "to_value": {"label": "冷静"},
                "reason": "主角调整了心态",
            }
        ],
    }
    action_contract = {
        "actors": [],
        "required_knowledge": [],
        "referenced_threads": [],
        "target_entities": [],
        "rule_refs": [],
    }

    async with session_factory() as db:
        await execute(
            db,
            """
            INSERT INTO choice_options
                (id, project_id, session_id, type, title, description,
                 scores, predicted_delta, action_contract, source, passed_filter)
            VALUES
                (:id, :pid, :sid, 'advance_main', '沉着应对', '主角调整心态',
                 '{}', CAST(:delta AS JSONB), CAST(:contract AS JSONB), 'llm', true)
            """,
            id=opt_id,
            pid=pid,
            sid=sid,
            delta=json_dumps(predicted_delta),
            contract=json_dumps(action_contract),
        )
        await db.commit()

    res = await client.post(
        f"/api/projects/{pid}/sessions/{sid}/select",
        json={"option_id": opt_id},
    )
    assert res.status_code == 200, res.text
    assert res.json()["state_version"] == 1


def test_normalize_items_recovers_stringified_json():
    """测试 items 为 JSON 字符串时能自动解析恢复。"""
    raw_str = (
        '[{"seq": 1, "entity_type": "character", "entity_id": "c1", '
        '"field": "current_emotion", "to_value": {"label": "冷静"}, "reason": "心绪平复"}]'
    )
    items = director_service._normalize_items(raw_str)
    assert items is not None
    assert len(items) == 1
    assert items[0]["entity_type"] == "character"
    assert items[0]["to_value"] == {"label": "冷静"}


def test_normalize_items_recovers_flat_token_stream():
    """测试从模型输出退化的扁平 token 序列中解包并重建 items、contract 和 intent。"""
    raw_tokens = [
        {"seq": 1, "entity_type": "character", "entity_id": "c1", "field": "current_emotion", "to_value": {"label": "冷静"}, "reason": "确认能力"},
        "{", "seq", 2, "entity_type", "character", "entity_id", "c1", "field", "plugin_data.current_time", "to_value", "21:00", "reason", "时间锚点",
        "entity_type", "goal", "entity_id", "g1", "field", "structural_progress", "to_value", "25", "reason", "进度25%",
        "action_contract", '{"actors":["c1"],"required_knowledge":[],"referenced_threads":[],"target_entities":[{"type":"character","id":"c1"}],"rule_refs":[]}',
        "dramatic_intent", '{"dramatic_goal":"试探","emotional_shift":"冷静","information_gap":"","dialogue_subtext":"","forbidden_reveals":[]}'
    ]
    extras: dict = {}
    items = director_service._normalize_items(raw_tokens, extra_out=extras)
    assert items is not None
    assert len(items) == 3
    assert items[0]["seq"] == 1
    assert items[1]["seq"] == 2
    assert items[1]["field"] == "plugin_data.current_time"
    assert items[2]["entity_type"] == "goal"
    assert items[2]["field"] == "structural_progress"

    # 验证 action_contract 与 dramatic_intent 被正确提取到 extras
    assert "action_contract" in extras
    assert extras["action_contract"]["actors"] == ["c1"]
    assert "dramatic_intent" in extras
    assert extras["dramatic_intent"]["dramatic_goal"] == "试探"


def test_normalize_contract_handles_json_string():
    """测试 action_contract 为 JSON 字符串时能自动解析。"""
    raw_contract_str = '{"actors":["c1"],"required_knowledge":[],"referenced_threads":[],"target_entities":[],"rule_refs":[]}'
    contract, errors = director_service._normalize_contract(raw_contract_str)
    assert contract is not None, f"contract={contract}, errors={errors}"
    assert errors == []
    assert contract["actors"] == ["c1"]

