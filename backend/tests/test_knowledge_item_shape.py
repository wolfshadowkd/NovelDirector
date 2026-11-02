"""`knowledge.add` 的 `to_value` 必须是对象，但模型经常只给一句人话。

真实故障（2026-11-01）：点「确认推进此步」报

    knowledge/add requires to_value.fact_key

库里那条选项长这样（`passed_filter` 还是 True，一路无阻到了作者眼前）：

    {"entity_type": "knowledge", "field": "add",
     "to_value": "腕表倒转与沈夜死亡时间点精确对应，腕表是观察工具"}

而规则模板给的是完整对象：

    {"fact": "...", "fact_key": "growth_ch1", "retention": "...", ...}

`projector._payload()` 把标量当成「没有可选参数」，`fact_key` 于是缺失，
错误直到**不可逆的那一步**才冒出来。字符串的语义本来是明确的——它就是那条
事实——所以在模型边界补成对象，而不是把它判成不可提交、让作者少一个选项。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.services import director as director_service
from app.services.state.rules import validate_items

FACT = "腕表倒转与沈夜死亡时间点精确对应，腕表是观察工具"


def _item(to_value) -> dict:
    return {
        "seq": 1,
        "entity_type": "knowledge",
        "entity_id": "11111111-1111-1111-1111-111111111111",
        "field": "add",
        "to_value": to_value,
    }


# ---------------------------------------------------------------------------
# 形状补正
# ---------------------------------------------------------------------------


def test_bare_string_becomes_a_fact_object():
    items = director_service._normalize_items([_item(FACT)])
    assert items is not None
    value = items[0]["to_value"]
    assert isinstance(value, dict)
    assert value["fact"] == FACT
    # fact_key 必须稳定：同一条事实两次得到同一个 key，才能命中去重。
    again = director_service._normalize_items([_item(FACT)])
    assert again[0]["to_value"]["fact_key"] == value["fact_key"]
    assert value["fact_key"].startswith("fact_")


def test_dict_without_fact_key_gets_one_but_keeps_the_rest():
    items = director_service._normalize_items(
        [_item({"fact": FACT, "retention": "persistent_across_loops"})]
    )
    value = items[0]["to_value"]
    assert value["fact"] == FACT
    assert value["retention"] == "persistent_across_loops"
    assert value["fact_key"].startswith("fact_")


def test_existing_fact_key_is_not_overwritten():
    items = director_service._normalize_items(
        [_item({"fact": FACT, "fact_key": "growth_ch1"})]
    )
    assert items[0]["to_value"]["fact_key"] == "growth_ch1"


def test_unusable_values_are_left_for_the_hard_filter():
    """既不是对象也不是非空字符串，就不能瞎补——交给规则判违规。"""
    for bad in (None, "", "   ", 42, ["a"]):
        items = director_service._normalize_items([_item(bad)])
        assert items[0]["to_value"] == bad


def test_different_facts_do_not_collide():
    a = director_service._normalize_items([_item("苏晚知道钟楼会逆跳")])
    b = director_service._normalize_items([_item("林昭拿到了怀表")])
    assert a[0]["to_value"]["fact_key"] != b[0]["to_value"]["fact_key"]


# ---------------------------------------------------------------------------
# 硬规则兜底
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rule_layer_rejects_a_shape_the_boundary_could_not_fix(
    client, project, session_factory
):
    pid = project["project"]["id"]
    async with session_factory() as session:
        violations = await validate_items(session, pid, [_item(42)], 1)
    assert [v["rule"] for v in violations] == ["knowledge_shape"]
    assert "fact_key" in violations[0]["message"]


# ---------------------------------------------------------------------------
# 端到端：模型给字符串，这一轮必须能提交
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_option_with_a_bare_string_fact_can_be_committed(
    client, project, session_factory, monkeypatch
):
    """这是作者报的那条路径：生成 → 点确认 → 不能再报 422。"""
    from app.services.model_gateway import GatewayResponse

    payload = {
        "options": [
            {
                "type": "advance_main",
                "title": "腕表倒转真相",
                "description": "林昭盯着秒针，发现它每次都停在同一个位置。",
                "risk_warning": "会惊动守夜人。",
                "scores": {"narrative_progress": 8},
                "items": [
                    # 模型只给一句人话——正是线上那条。
                    {"seq": 1, "entity_type": "knowledge", "entity_id": "c1",
                     "field": "add", "to_value": FACT}
                ],
                "action_contract": {
                    "actors": ["c1"],
                    "required_knowledge": [],
                    "referenced_threads": [],
                    "target_entities": [],
                    "rule_refs": ["character_alive"],
                },
            }
        ]
    }

    async def fake_invoke(*, node, messages, **kwargs):
        return GatewayResponse(
            content="{}", parsed_json=payload, node=node,
            provider="stub", model="stub-v1", latency_ms=1,
        )

    monkeypatch.setattr("app.services.director.model_gateway.invoke", fake_invoke)
    monkeypatch.setattr(
        director_service.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(provider="openai_compatible"),
    )

    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "knowledge-shape"},
    )
    assert batch.status_code == 200, batch.text
    option = next(o for o in batch.json()["options"] if o["title"] == "腕表倒转真相")

    # 落库的 predicted_delta 已经是对象，不是那句裸字符串。
    stored = option["predicted_delta"]["items"][0]["to_value"]
    assert isinstance(stored, dict) and stored["fact"] == FACT

    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": option["id"]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["state_version"] == 1

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT fact, fact_key FROM character_knowledge "
                    "WHERE project_id = :pid AND fact = :fact"
                ),
                {"pid": pid, "fact": FACT},
            )
        ).mappings().one()
    assert row["fact"] == FACT
    assert row["fact_key"].startswith("fact_")


# ---------------------------------------------------------------------------
# 提交边界：修复前就已经生成、正摆在作者眼前的那条选项
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_option_stored_before_the_fix_is_still_committable(
    client, project, session_factory
):
    """库里已经存着裸字符串时，点「确认推进此步」不能因为升级而变成 422。

    作者报错时，那条选项早就落库了（`passed_filter=True`）。只在模型边界补形状
    救不了它——提交边界必须能修好已经存在的坏形状，否则作者唯一的路是「换一批」，
    而那是不可逆那一步之前最不该出现的死胡同。
    """
    import json

    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()

    async with session_factory() as session:
        character_id = str(
            (
                await session.execute(
                    text("SELECT id FROM characters WHERE project_id = :pid LIMIT 1"),
                    {"pid": pid},
                )
            ).scalar_one()
        )
        option_id = str(
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO choice_options
                            (project_id, session_id, type, title, description,
                             predicted_delta, action_contract, scores, passed_filter)
                        VALUES
                            (:pid, :sid, 'advance_main', '腕表倒转真相', '旧数据',
                             CAST(:delta AS jsonb), CAST(:contract AS jsonb),
                             '{}'::jsonb, TRUE)
                        RETURNING id
                        """
                    ),
                    {
                        "pid": pid,
                        "sid": ds["id"],
                        # 修复前线上那条的真实形状：to_value 是一句裸字符串。
                        "delta": json.dumps(
                            {
                                "summary": "林昭确认腕表与沈夜死亡时间点对应",
                                "items": [
                                    {
                                        "seq": 1,
                                        "entity_type": "knowledge",
                                        "entity_id": character_id,
                                        "field": "add",
                                        "to_value": FACT,
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        ),
                        "contract": json.dumps(
                            {
                                "actors": [character_id],
                                "required_knowledge": [],
                                "referenced_threads": [],
                                "target_entities": [],
                                "rule_refs": ["character_alive"],
                            }
                        ),
                    },
                )
            ).scalar_one()
        )
        await session.commit()

    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": option_id},
    )
    assert res.status_code == 200, res.text

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT fact, fact_key FROM character_knowledge "
                    "WHERE project_id = :pid AND character_id = :cid AND fact = :fact"
                ),
                {"pid": pid, "cid": character_id, "fact": FACT},
            )
        ).mappings().one()
    assert row["fact"] == FACT
    # 与模型边界推导出的 key 一致：两条路径不能给出不同的 key，否则去重会失效。
    assert row["fact_key"] == director_service.normalize_knowledge_value(FACT)["fact_key"]
