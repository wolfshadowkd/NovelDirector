"""Regression tests for the P2 observability / consistency batch.

Covers the defects recorded in `docs/review/CODE_VS_DESIGN_REVIEW.md` §5:

* P2-3 `analytics_events` was never written;
* P2-2 no re-roll / re-render cost breaker, counters never incremented;
* P2-4 `validate_action_contract` issued one query per contract entity;
* P2-1 error envelope did not follow the M1 `{"error": {...}}` contract;
* P2-7 entity tables had two sources of truth.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.services.state import field_dictionary
from app.services.state.rules import validate_action_contract
from app.services.state.service import ENTITY_LOOKUP

USER = "00000000-0000-0000-0000-000000000001"


async def _events(session_factory, project_id: str) -> list[dict]:
    async with session_factory() as session:
        result = await session.execute(
            text(
                "SELECT event_type, payload FROM analytics_events "
                "WHERE project_id = :pid ORDER BY created_at, event_type"
            ),
            {"pid": project_id},
        )
        return [dict(row) for row in result.mappings().all()]


async def _open_session(client, project) -> dict:
    response = await client.post(
        f"/api/projects/{project['project']['id']}/chapters/"
        f"{project['chapter_id']}/sessions"
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_analytics_tracks_option_funnel(client, project, session_factory):
    """option_shown -> option_rerolled -> option_chosen, plus custom_input."""
    pid = project["project"]["id"]

    # Turn 1 + a re-roll on one session, then a choice (which closes the session).
    ds = await _open_session(client, project)
    options = (
        await client.post(
            f"/api/projects/{pid}/sessions/{ds['id']}/options",
            headers={"X-Idempotency-Key": "obs-options"},
        )
    ).json()["options"]
    assert options

    rerolled = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/reroll",
        headers={"X-Idempotency-Key": "obs-reroll"},
    )
    assert rerolled.status_code == 200, rerolled.text
    reroll_options = rerolled.json()["options"]

    chosen = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": options[0]["id"]},
        headers={"X-Idempotency-Key": "obs-select"},
    )
    assert chosen.status_code == 200, chosen.text

    # A custom input needs its own session: selecting closes the previous one.
    ds2 = await _open_session(client, project)
    custom = await client.post(
        f"/api/projects/{pid}/sessions/{ds2['id']}/custom",
        json={"text": "主角去钟楼底下等那个报时的人。"},
        headers={"X-Idempotency-Key": "obs-custom"},
    )
    assert custom.status_code == 200, custom.text

    events = await _events(session_factory, pid)
    kinds = [e["event_type"] for e in events]
    # One `option_shown` per generated option, on the first turn and the re-roll.
    assert kinds.count("option_shown") == len(options) + len(reroll_options)
    assert kinds.count("option_chosen") == 1
    assert kinds.count("option_rerolled") == 1
    assert kinds.count("custom_input") == 1

    chosen_payload = next(e["payload"] for e in events if e["event_type"] == "option_chosen")
    assert chosen_payload["option_id"] == options[0]["id"]
    assert chosen_payload["option_type"] == options[0]["type"]
    assert chosen_payload["state_version"] == 1
    assert chosen_payload["idempotent_replay"] is False

    reroll_payload = next(e["payload"] for e in events if e["event_type"] == "option_rerolled")
    assert reroll_payload["chapter_reroll_count"] == 1
    assert reroll_payload["option_count"] == len(reroll_options)

    shown = next(e["payload"] for e in events if e["event_type"] == "option_shown")
    assert shown["passed_filter"] is True
    assert shown["filter_rules"] == []
    assert shown["reroll"] is False


@pytest.mark.asyncio
async def test_chapter_reroll_budget_breaker(client, project, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "max_rerolls_per_chapter", 1)
    pid = project["project"]["id"]
    ds = await _open_session(client, project)

    first = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/reroll",
        headers={"X-Idempotency-Key": "budget-1"},
    )
    assert first.status_code == 200, first.text

    blocked = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/reroll",
        headers={"X-Idempotency-Key": "budget-2"},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "4001"
    assert "budget exhausted" in blocked.json()["error"]["message"]
    assert blocked.json()["error"]["details"]["reroll_count"] == 1

    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT reroll_count FROM chapters WHERE id = :cid"),
                {"cid": project["chapter_id"]},
            )
        ).mappings().one()
    assert int(row["reroll_count"]) == 1


@pytest.mark.asyncio
async def test_scene_reroll_budget_is_independent(client, project, monkeypatch):
    monkeypatch.setattr(settings, "max_rerolls_per_scene", 1)
    pid = project["project"]["id"]
    ds = await _open_session(client, project)
    assert ds["scene_id"]

    assert (
        await client.post(
            f"/api/projects/{pid}/sessions/{ds['id']}/reroll",
            headers={"X-Idempotency-Key": "scene-1"},
        )
    ).status_code == 200

    blocked = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/reroll",
        headers={"X-Idempotency-Key": "scene-2"},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["details"]["scene_id"] == ds["scene_id"]


@pytest.mark.asyncio
async def test_rerender_budget_breaker(client, project, session_factory, monkeypatch):
    """`max_render_rounds` finally caps how many extra takes a Beat may get."""
    monkeypatch.setattr(settings, "max_render_rounds", 1)
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # A Beat only gets a current spec once a Delta has been assigned to it.
    ds = await _open_session(client, project)
    options = (
        await client.post(
            f"/api/projects/{pid}/sessions/{ds['id']}/options",
            headers={"X-Idempotency-Key": "rr-options"},
        )
    ).json()["options"]
    selected = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": options[0]["id"]},
        headers={"X-Idempotency-Key": "rr-select"},
    )
    assert selected.status_code == 200, selected.text

    async with session_factory() as session:
        beat = (
            await session.execute(
                text(
                    "SELECT b.id FROM beats b JOIN beat_render_specs s ON s.beat_id = b.id "
                    "WHERE b.chapter_id = :cid AND s.is_current LIMIT 1"
                ),
                {"cid": cid},
            )
        ).mappings().one()
    beat_id = str(beat["id"])

    first = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat_id}/rerender",
        json={"style_preference": "more_dramatic"},
    )
    assert first.status_code == 200, first.text

    # `max_render_rounds` counts extra takes, so a second take is still allowed.
    second = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat_id}/rerender",
        json={"style_preference": "more_dialogue"},
    )
    assert second.status_code == 200, second.text

    blocked = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat_id}/rerender",
        json={"style_preference": "more_action"},
    )
    assert blocked.status_code == 409, blocked.text
    assert "re-render budget exhausted" in blocked.json()["error"]["message"]
    assert blocked.json()["error"]["details"]["beat_id"] == beat_id
    assert blocked.json()["error"]["details"]["limit"] == 1


@pytest.mark.asyncio
async def test_finalize_and_rollback_are_instrumented(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    ds = await _open_session(client, project)
    options = (
        await client.post(
            f"/api/projects/{pid}/sessions/{ds['id']}/options",
            headers={"X-Idempotency-Key": "life-options"},
        )
    ).json()["options"]
    assert (
        await client.post(
            f"/api/projects/{pid}/sessions/{ds['id']}/select",
            json={"option_id": options[0]["id"]},
            headers={"X-Idempotency-Key": "life-select"},
        )
    ).status_code == 200

    await client.post(f"/api/projects/{pid}/sessions/{ds['id']}/conclude")

    assert (
        await client.post(
            f"/api/projects/{pid}/chapters/{cid}/render",
            headers={"X-Idempotency-Key": "life-render"},
        )
    ).status_code == 200
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/review")).status_code == 200
    finalized = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert finalized.status_code == 200, finalized.text

    rolled = await client.post(
        f"/api/projects/{pid}/rollback",
        json={"target_version": 0, "note": "回到开头"},
    )
    assert rolled.status_code == 200, rolled.text

    events = await _events(session_factory, pid)
    finalized_payload = next(
        e["payload"] for e in events if e["event_type"] == "chapter_finalized"
    )
    assert finalized_payload["chapter_id"] == cid
    assert finalized_payload["state_version"] == 1
    assert finalized_payload["branch_no"] == 1
    assert finalized_payload["review_round"] >= 1

    rollback_payload = next(
        e["payload"] for e in events if e["event_type"] == "rollback_executed"
    )
    assert rollback_payload["from_state_version"] == 1
    assert rollback_payload["target_state_version"] == 0
    assert rollback_payload["source_branch_no"] == 1
    assert rollback_payload["new_branch_no"] == 2
    assert rollback_payload["superseded_delta_count"] == 1
    assert rollback_payload["invalidated_chapter_count"] == 1


class _StubResponse:
    status_code = 200

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload

    @property
    def text(self) -> str:
        return "stub"


#: 模型「正常返回」时的一条可用方案。真实 provider 拿不到可用选项会直接 422，
#: 所以成本归属用例必须让 stub 交回一条能过校验的选项，而不是空列表。
_USABLE_OPTION = {
    "options": [
        {
            "type": "advance_main",
            "title": "回到值班室核对记录",
            "description": "先把这一夜的异常登记清楚。",
            "items": [
                {
                    "seq": 1,
                    "entity_type": "character",
                    "field": "current_emotion",
                    "to_value": {"label": "冷静"},
                }
            ],
            "action_contract": {
                "actors": [],
                "required_knowledge": [],
                "referenced_threads": [],
                "target_entities": [],
                "rule_refs": [],
            },
            "dramatic_intent": {"dramatic_goal": "冲击力"},
        }
    ]
}


def _stub_client_class(*contents: str):
    """按调用顺序返回给定的 content 序列（用尽后重复最后一条）。"""

    class _C:
        calls = 0

        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> bool:
            return False

        async def post(self, url, headers=None, json=None):
            index = min(type(self).calls, len(contents) - 1)
            type(self).calls += 1
            return _StubResponse(
                {
                    "choices": [{"message": {"content": contents[index]}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                }
            )

    return _C


@pytest.mark.asyncio
async def test_model_cost_is_attributed_to_a_director_round(
    client, project, session_factory, monkeypatch
):
    """评审 D6：一「轮」可能触发多次调用，成本要能按轮汇总。

    旧实现里 Director 的调用根本不写 `usage_records`（没传 session/user_id），
    于是「导演台花了多少钱」在账本上是 0，而正文渲染的花费却有记录。
    """
    from types import SimpleNamespace

    import app.services.model_gateway as gateway_module

    pid = project["project"]["id"]

    # provider 报成非 fake，才会真的走 Director 节点。
    monkeypatch.setattr(
        gateway_module.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="openai_compatible",
            base_url="http://stub.invalid/v1",
            api_key="",
            temperature=0.7,
            max_tokens=512,
            timeout=5.0,
        ),
    )
    # 第一次调用故意交回空 options：真实 provider 会就地在**同一轮**里重试，
    # 那次重试的账必须还落本轮。之后交回可用选项，让这一轮能提交。
    monkeypatch.setattr(
        gateway_module,
        "httpx",
        SimpleNamespace(
            AsyncClient=_stub_client_class('{"options": []}', json.dumps(_USABLE_OPTION, ensure_ascii=False))
        ),
    )

    ds = await _open_session(client, project)
    first = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "cost-round-1"},
    )
    assert first.status_code == 200, first.text
    assert first.json()["round_no"] == 1

    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT node, round_no FROM usage_records "
                    "WHERE project_id = :pid ORDER BY id"
                ),
                {"pid": pid},
            )
        ).mappings().all()

    assert rows, "director calls must be billed"
    assert {row["node"] for row in rows} == {"director"}
    assert {int(row["round_no"]) for row in rows} == {1}

    # 提交一轮后再生成，费用归到第 2 轮，而不是把两轮算成一次。
    selected = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/select",
        json={"option_id": first.json()["options"][0]["id"]},
        headers={"X-Idempotency-Key": "cost-select"},
    )
    assert selected.status_code == 200, selected.text

    second = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "cost-round-2"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["round_no"] == 2

    async with session_factory() as session:
        rounds = [
            int(row["round_no"])
            for row in (
                await session.execute(
                    text(
                        "SELECT round_no FROM usage_records "
                        "WHERE project_id = :pid AND node = 'director' ORDER BY id"
                    ),
                    {"pid": pid},
                )
            ).mappings().all()
        ]
    # 第一轮被空 options 打回一次后在同一轮内重试：重试的账必须仍然落在**本轮**，
    # 把重试记成下一轮会让作者看到的轮次费用翻倍错位。
    assert set(rounds) == {1, 2}
    assert rounds == sorted(rounds)
    assert rounds.count(1) >= 1 and rounds.count(2) >= 1


@pytest.mark.asyncio
async def test_error_envelope_matches_m1_contract(client):
    missing = await client.get("/api/projects/00000000-0000-0000-0000-0000000000ff")
    assert missing.status_code == 404
    body = missing.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == "NOT_FOUND"
    assert isinstance(body["error"]["message"], str)

    invalid = await client.post("/api/projects", json={"title": ""})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    assert invalid.json()["error"]["details"]


@pytest.mark.asyncio
async def test_action_contract_validation_is_batched_and_precise(client, project, session_factory):
    pid = project["project"]["id"]
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    protagonist = next(c for c in state["characters"] if c["role"] == "protagonist")
    alive_id = protagonist["id"]
    dead_or_missing = "00000000-0000-0000-0000-0000000000aa"

    async with session_factory() as session:
        violations = await validate_action_contract(
            session,
            pid,
            {
                "actors": [alive_id, dead_or_missing],
                "required_knowledge": [
                    {"character_id": alive_id, "fact_key": "unknown-fact"},
                    {"character_id": alive_id},
                ],
                "referenced_threads": [dead_or_missing],
                "target_entities": [
                    {"type": "character", "id": dead_or_missing},
                    {"type": "spaceship", "id": dead_or_missing},
                ],
                "rule_refs": ["character_alive", "no_such_rule"],
            },
        )

    rules = [v["rule"] for v in violations]
    assert rules.count("character_alive") == 1
    assert rules.count("character_knows") == 2
    assert rules.count("thread_open") == 1
    assert rules.count("entity_ref") == 2
    assert rules.count("contract") == 1
    assert not any(v["rule"] == "character_alive" for v in violations if v["rule"] == "entity_ref")
    assert all("character_alive" != v["message"][:15] for v in violations)


def test_entity_table_single_source_of_truth():
    """P2-7: one map, so a new entity type cannot be half-added."""
    tables = {entity_type: table for entity_type, (table, _) in ENTITY_LOOKUP.items()}
    assert tables == field_dictionary.ENTITY_TABLE
    assert set(field_dictionary.FIELD_DICTIONARY) <= set(field_dictionary.ENTITY_TABLE)
    for entity_type, (_, id_column) in ENTITY_LOOKUP.items():
        expected = "project_id" if entity_type == "world" else "id"
        assert id_column == expected


@pytest.mark.asyncio
async def test_project_metadata_comes_from_taxonomy(client):
    """P2-6: tags/plugin follow the chosen genre instead of a demo constant."""
    apocalypse = await client.post(
        "/api/projects",
        json={
            "title": "末世试作",
            "seed_idea": "海平面上涨后的第七年。",
            "genre_primary": "apocalypse",
        },
    )
    assert apocalypse.status_code == 201, apocalypse.text
    project = apocalypse.json()["project"]
    assert project["genre_tags"] == ["末世"]
    assert project["genre_plugin"] == "apocalypse"

    city = await client.post(
        "/api/projects",
        json={
            "title": "都市试作",
            "seed_idea": "凌晨两点的便利店。",
            "genre_primary": "modern_city",
            "tags": ["治愈", "群像"],
        },
    )
    assert city.status_code == 201, city.text
    city_project = city.json()["project"]
    assert city_project["genre_tags"] == ["治愈", "群像"]
    assert city_project["genre_plugin"] is None
