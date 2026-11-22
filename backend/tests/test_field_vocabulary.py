"""字段词表只有一份：文档 §6.7 / `docs/schema-v2.sql` 的触发器口径。

这一组用例锁住三件事：

1. **应用层词表 ⊆ 真库词表**：`FIELD_DICTIONARY` 里出现的每个字段，DB 触发器
   都必须放行，否则作者点「确认推进此步」时拿到的是 500 而不是 422。
2. **真库多出来的只能是旧字段**：DB 比应用多认的字段，必须逐一登记在
   `LEGACY_FIELDS` 里并写明落到哪一列。多出来又不认识，就是词表又裂了。
3. **文档口径真的能写进状态**：`current_emotion` / `plugin_data.*` /
   `character_goal` / `knowledge.remove` / `world.rule_exception` /
   `goal.structural_progress` 各走一遍提交 + 读状态 + 对账。
"""

from __future__ import annotations

import os
import re

import pytest
from sqlalchemy import create_engine, text

from app.schemas.contracts import DeltaDraft, DeltaItemIn
from app.services.common import json_dumps
from app.services.state.field_dictionary import (
    FIELD_DICTIONARY,
    FIELD_PREFIXES,
    LEGACY_FIELDS,
    is_allowed_field,
)
from app.services.state.service import commit_delta

USER = "00000000-0000-0000-0000-000000000001"

_ASYNC_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector_test",
)
SYNC_URL = os.getenv(
    "TEST_DATABASE_URL_SYNC",
    _ASYNC_URL.replace("+asyncpg", "+psycopg2"),
)


@pytest.fixture(scope="module")
def engine():
    engine = create_engine(SYNC_URL)
    yield engine
    engine.dispose()

_WHEN = re.compile(r"WHEN '([a-z_]+)'\s+THEN(.*?)(?=WHEN '|ELSE)", re.DOTALL)


def _trigger_vocabulary(conn) -> dict[str, tuple[set[str], set[str]]]:
    """从真库的 `validate_delta_item_field()` 里读出 (字段集, 前缀集)。"""
    body = conn.execute(
        text("SELECT pg_get_functiondef(oid) FROM pg_proc WHERE proname='validate_delta_item_field'")
    ).scalar_one()
    out: dict[str, tuple[set[str], set[str]]] = {}
    for entity_type, block in _WHEN.findall(body):
        # `LIKE 'plugin_data.%'` 是命名空间；`IN (...)` 里的引号字面量是字段名。
        # 注意 `plugin_state` 这类「既是前缀根、又是旧整体字段」的名字会在两处都
        # 出现，两边都要留着：前缀归 FIELD_PREFIXES，字面量归 LEGACY_FIELDS。
        prefixes = {
            match + "."
            for match in re.findall(r"LIKE '([a-z_]+)\.%'", block)
        }
        literals = set(re.findall(r"'([a-z_]+)'", block))
        out[entity_type] = (literals, prefixes)
    return out


def test_app_vocabulary_is_a_subset_of_the_database(engine):
    with engine.connect() as conn:
        live = _trigger_vocabulary(conn)

    for entity_type, fields in FIELD_DICTIONARY.items():
        assert entity_type in live, f"真库触发器不认识 entity_type {entity_type}"
        db_fields, db_prefixes = live[entity_type]
        assert fields <= db_fields, f"{entity_type} 有字段 DB 不放行：{fields - db_fields}"
        assert set(FIELD_PREFIXES.get(entity_type, ())) <= db_prefixes, (
            f"{entity_type} 有命名空间 DB 不放行："
            f"{set(FIELD_PREFIXES.get(entity_type, ())) - db_prefixes}"
        )


def test_database_extras_are_exactly_the_legacy_fields(engine):
    """真库多认的字段必须都有登记，且都写明落哪一列。"""
    with engine.connect() as conn:
        live = _trigger_vocabulary(conn)

    for entity_type, (db_fields, _prefixes) in live.items():
        extra = db_fields - FIELD_DICTIONARY.get(entity_type, set())
        declared = set(LEGACY_FIELDS.get(entity_type, {}))
        assert extra == declared, (
            f"{entity_type}：真库多认 {sorted(extra)}，LEGACY_FIELDS 声明 {sorted(declared)}。"
            "两边必须一致——多出来又不认识，说明词表又裂了。"
        )
    for entity_type, mapping in LEGACY_FIELDS.items():
        for field, column in mapping.items():
            assert column, f"{entity_type}.{field} 没写明落到哪一列"


def test_legacy_fields_are_read_only():
    """旧字段只给「读旧账」和「提交升级前的旧选项」用，模型边界一律拒绝。"""
    assert not is_allowed_field("character", "emotion")
    assert not is_allowed_field("character", "current_goal")
    assert not is_allowed_field("relationship", "trust")
    assert is_allowed_field("character", "emotion", legacy=True)
    assert is_allowed_field("relationship", "trust", legacy=True)
    assert is_allowed_field("character", "current_emotion")
    assert is_allowed_field("character", "plugin_data.echo_level")
    assert is_allowed_field("world", "plugin_state.danger_index")
    # 前缀本身不是字段：投影器不知道该合并哪一把键。
    assert not is_allowed_field("character", "plugin_data.")
    assert not is_allowed_field("character", "plugin_data")


# ---------------------------------------------------------------------------
# 端到端：文档口径的字段真的能写进状态，且重放与库对得上
# ---------------------------------------------------------------------------


def _draft(project: dict, items: list[dict], summary: str) -> DeltaDraft:
    return DeltaDraft(
        source="user_custom",
        chapter_id=project["chapter_id"],
        scene_id=project["scene_id"],
        summary=summary,
        items=[DeltaItemIn(**item, seq=index + 1) for index, item in enumerate(items)],
    )


async def _commit(session_factory, project, items, *, key, expected=0, summary="vocab"):
    async with session_factory() as session:
        result = await commit_delta(
            session,
            project["project"]["id"],
            _draft(project, items, summary),
            user_id=USER,
            expected_state_version=expected,
            idempotency_key=key,
        )
        await session.commit()
    return result


async def _state(client, pid: str) -> dict:
    return (await client.get(f"/api/projects/{pid}/state")).json()


@pytest.mark.asyncio
async def test_current_emotion_lands_as_a_structured_object(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["character_ids"]["苏晚"]
    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "character",
            "entity_id": cid,
            "field": "current_emotion",
            "to_value": {"label": "警惕", "intensity": 0.7, "cause": "钟声又响了"},
        }],
        key="emotion-object",
    )

    state = await _state(client, pid)
    hero = next(c for c in state["characters"] if c["id"] == cid)
    assert hero["current_emotion"] == {
        "label": "警惕",
        "intensity": 0.7,
        "cause": "钟声又响了",
    }
    # 一句话写法也收得住：裸字符串变成 {label}。
    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "character",
            "entity_id": cid,
            "field": "current_emotion",
            "to_value": "疲惫",
        }],
        key="emotion-string",
        expected=1,
    )
    hero = next(c for c in (await _state(client, pid))["characters"] if c["id"] == cid)
    assert hero["current_emotion"] == {"label": "疲惫"}
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_plugin_data_namespace_merges_one_key(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["character_ids"]["苏晚"]
    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "character",
            "entity_id": cid,
            "field": "plugin_data.time_rewind_used",
            "to_value": 1,
        }],
        key="plugin-data",
    )
    state = await _state(client, pid)
    hero = next(c for c in state["characters"] if c["id"] == cid)
    assert hero["plugin_data"]["time_rewind_used"] == 1
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_character_goal_stack_add_then_achieve(client, project, session_factory):
    """文档 §6.10：人物目标栈走 Delta，add 建条目、achieve 收口。"""
    pid = project["project"]["id"]
    cid = project["character_ids"]["苏晚"]
    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "character_goal",
            "field": "add",
            "to_value": {
                "character_id": cid,
                "content": "查清第十三声钟的来源",
                "horizon": "scene",
                "priority": 2,
            },
        }],
        key="goal-add",
    )

    state = await _state(client, pid)
    assert len(state["character_goals"]) == 1
    goal = state["character_goals"][0]
    assert goal["content"] == "查清第十三声钟的来源"
    assert goal["status"] == "active"
    assert goal["character_id"] == cid
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []

    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "character_goal",
            "entity_id": goal["id"],
            "field": "achieve",
            "to_value": {},
        }],
        key="goal-achieve",
        expected=1,
    )
    goal = (await _state(client, pid))["character_goals"][0]
    assert goal["status"] == "achieved"
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_character_goal_add_requires_a_character(client, project):
    """`add` 的归属人物写在 to_value.character_id 里；缺了就是可读的 422。"""
    pid = project["project"]["id"]
    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": project["chapter_id"],
                "summary": "没有归属人物的目标",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character_goal",
                        "field": "add",
                        "to_value": {"content": "飘在空中的目标"},
                    }
                ],
            }
        },
    )
    assert response.status_code == 422, response.text
    assert "character_id" in response.text


@pytest.mark.asyncio
async def test_knowledge_remove_forgets_a_fact(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["character_ids"]["苏晚"]
    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "knowledge",
            "entity_id": cid,
            "field": "add",
            "to_value": {"fact_key": "bell_13", "fact": "第十三声钟不是钟楼敲的"},
        }],
        key="know-add",
    )
    assert any(
        k["fact_key"] == "bell_13" for k in (await _state(client, pid))["knowledge"]
    )

    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "knowledge",
            "entity_id": cid,
            "field": "remove",
            "to_value": {"fact_key": "bell_13"},
        }],
        key="know-remove",
        expected=1,
    )
    assert not any(
        k["fact_key"] == "bell_13" for k in (await _state(client, pid))["knowledge"]
    )
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_world_plugin_state_and_rule_exception(client, project, session_factory):
    pid = project["project"]["id"]
    await _commit(
        session_factory,
        project,
        [
            {
                "entity_type": "world",
                "field": "plugin_state.danger_index",
                "to_value": 0.62,
            },
            {
                "entity_type": "world",
                "field": "rule_exception",
                "to_value": {"text": "铜钥匙可以打断回声"},
            },
        ],
        key="world-state",
    )
    world = (await _state(client, pid))["world"]
    assert world["plugin_state"]["danger_index"] == 0.62
    assert world["plugin_state"]["rule_exceptions"] == [
        {"text": "铜钥匙可以打断回声"}
    ]
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_goal_status_and_structural_progress(client, project, session_factory):
    pid = project["project"]["id"]
    state = await _state(client, pid)
    chapter_goal = next(g for g in state["goal_progress"] if g["level"] == "chapter")

    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "goal",
            "entity_id": chapter_goal["id"],
            "field": "structural_progress",
            "to_value": 40,
        }],
        key="goal-progress",
    )
    row = next(
        g for g in (await _state(client, pid))["goal_progress"]
        if g["id"] == chapter_goal["id"]
    )
    assert float(row["progress"]) == 40.0

    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "goal",
            "entity_id": chapter_goal["id"],
            "field": "status",
            "to_value": "已放弃",
        }],
        key="goal-status",
        expected=1,
    )
    row = next(
        g for g in (await _state(client, pid))["goal_progress"]
        if g["id"] == chapter_goal["id"]
    )
    assert row["status"] == "abandoned"
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_legacy_field_is_still_committable_and_replays(client, project, session_factory):
    """升级前已生成的选项带着 `character.emotion`：仍然能提交、能重放、能对账。"""
    pid = project["project"]["id"]
    cid = project["character_ids"]["苏晚"]
    await _commit(
        session_factory,
        project,
        [{
            "entity_type": "character",
            "entity_id": cid,
            "field": "emotion",
            "to_value": "警觉",
        }],
        key="legacy-emotion",
    )
    hero = next(c for c in (await _state(client, pid))["characters"] if c["id"] == cid)
    assert hero["emotion"] == "警觉"
    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []


@pytest.mark.asyncio
async def test_old_genesis_without_new_columns_still_reconciles(
    client, project, session_factory
):
    """旧 schema 写下的 Genesis 缺 `traits` / `current_emotion` 时不能永久报差异。

    快照是某一版 schema 下的状态副本。今天给 StateView 加了列，老快照里没有这些
    键，`load_state` 却一定会读出来——不补默认值的话，对账会报一条永远修不掉的
    「库里是 `[]`、重放里没有这个键」。

    模拟必须两头都还原：列还不存在的那一版代码既不会往快照里写这个键，也不会给
    运行时表写值（`NOT NULL DEFAULT` 会自己兜底）。只抹快照、库里留着真值，那
    就是**真差异**而不是幽灵差异，对账报出来才是对的。
    """
    pid = project["project"]["id"]
    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT id, snapshot FROM state_snapshots "
                    "WHERE project_id = :pid AND kind = 'initial'"
                ),
                {"pid": pid},
            )
        ).mappings().one()
        body = row["snapshot"]
        for char in body["state"]["characters"]:
            char.pop("traits", None)
            char.pop("current_emotion", None)
            char.pop("flaw", None)
        await session.execute(
            text(
                "UPDATE characters SET flaw = NULL, traits = '{}', "
                "current_emotion = '{}'::jsonb WHERE project_id = :pid"
            ),
            {"pid": pid},
        )
        # Genesis 是冻结的：模拟旧 schema 的快照必须临时关掉守卫。
        await session.execute(
            text("ALTER TABLE state_snapshots DISABLE TRIGGER trg_guard_frozen_snapshot")
        )
        await session.execute(
            text("UPDATE state_snapshots SET snapshot = CAST(:body AS JSONB) WHERE id = :id"),
            {"body": json_dumps(body), "id": row["id"]},
        )
        await session.execute(
            text("ALTER TABLE state_snapshots ENABLE TRIGGER trg_guard_frozen_snapshot")
        )
        await session.commit()

    assert (await client.get(f"/api/projects/{pid}/state/reconcile")).json()["diffs"] == []
