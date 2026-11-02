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
async def test_degraded_round_options_carry_rule_template_source(client, project):
    """provider=fake 走的就是降级路径：接口必须把 source 原样下发。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = (
        await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/options",
            headers={"X-Idempotency-Key": "opt-source"},
        )
    ).json()

    assert batch["degraded"] is True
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
