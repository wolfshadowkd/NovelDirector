"""模型给的实体引用绝不能直接进 SQL。

真实故障（2026-11-01）：导演台每轮 500，日志是

    sqlalchemy.exc.DBAPIError: (asyncpg.Error) invalid input for query argument
    $3: '009c574a-9d43-716971cda1af' (invalid UUID '009c574a-9d43-716971cda1af':
    length must be between 32..36 characters, got 26)
    [SQL: SELECT id, name, status FROM characters WHERE project_id = $1 AND id IN ($2, $3)]

原因不是「模型给了个不存在的 id」，而是 prompt 让它**逐字复制 UUID**：

    【实体 ID 白名单】- character: 林越=69c78cbe-304e-402b-946f-539561e0c81c

UUID 是高熵字符串，LLM 复制不可靠。实测它交回了
`69c78cbe-304e-402b-8bc5-e9572fa4521c`——前半段取自林越、后半段取自陈默，
格式合法但指向不存在的人；还交回了 `009c574a-9d43-716971cda1af`，26 个字符，
连格式都不合法，asyncpg 在绑定参数阶段就抛错。

两层防线，这里都钉住：

1. prompt 只给短代号（`c1`），落库前换回真 UUID——从根上不让模型碰 UUID；
2. 万一还是拿到非法 id，硬过滤把它判成「实体不存在」，而不是 500。
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from app.services import director as director_service
from app.services import director_context
from app.services.state.rules import validate_action_contract

#: 日志里那条真实输出：26 字符，格式不合法。
MALFORMED = "009c574a-9d43-716971cda1af"
#: 日志里那条「格式合法但拼错」的输出。
MANGLED = "69c78cbe-304e-402b-8bc5-e9572fa4521c"

HERO = "11111111-1111-1111-1111-111111111111"
ALLY = "22222222-2222-2222-2222-222222222222"
THREAD = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


def _state() -> dict:
    return {
        "characters": [
            {"id": HERO, "name": "林越", "role": "protagonist", "status": "alive"},
            {"id": ALLY, "name": "陈默", "role": "ally", "status": "alive"},
            # 重名：不能靠名字定位。
            {"id": "33333333-3333-3333-3333-333333333333", "name": "无名",
             "role": "supporting", "status": "alive"},
            {"id": "44444444-4444-4444-4444-444444444444", "name": "无名",
             "role": "supporting", "status": "alive"},
        ],
        "threads": [
            {"id": THREAD, "name": "主线：救回陈默", "type": "main", "state": "open"}
        ],
        "relationships": [
            {
                "id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                "from_character": HERO,
                "to_character": ALLY,
                "trust": 60,
            }
        ],
        "foreshadows": [],
        "timeline": [],
    }


def _context() -> director_context.DirectorContext:
    ctx = director_context.DirectorContext()
    ctx.whitelist = director_context._whitelist(_state())
    director_context._index_handles(ctx)
    return ctx


# ---------------------------------------------------------------------------
# 第一层：短代号
# ---------------------------------------------------------------------------


def test_whitelist_gives_handles_and_no_uuids():
    ctx = _context()
    assert ctx.handles["c1"] == HERO
    assert ctx.handles["c2"] == ALLY
    assert ctx.handles["t1"] == THREAD

    block = director_context.whitelist_block(ctx)
    assert "林越=c1" in block and "陈默=c2" in block
    assert not UUID_RE.search(block), f"白名单里不该出现 UUID：{block}"


def test_relationship_label_uses_names_not_uuids():
    """关系行曾经把 from/to 的 UUID 直接拼进 prompt——模型照抄必错。"""
    label = director_context.entity_label(
        "relationship", _state()["relationships"][0], director_context._name_map(_state())
    )
    assert label == "林越→陈默"
    assert not UUID_RE.search(label)


def test_resolve_accepts_handle_uuid_and_unique_label():
    ctx = _context()
    assert ctx.resolve("c1") == HERO
    # 完整 UUID 原样通过（fake provider 与旧 prompt 走这条路）。
    assert ctx.resolve(MANGLED) == MANGLED
    # 标签可以兜底——模型很擅长抄名字。
    assert ctx.resolve("林越", "character") == HERO
    # 重名的标签不猜。
    assert ctx.resolve("无名", "character") is None
    # 垃圾值认不出来。
    assert ctx.resolve(MALFORMED) is None
    assert ctx.resolve("") is None


#: 真实故障（2026-11-14 turn 7）：模型写 `{"type":"world","id":"g3"}`。`g3` 是
#: **目标**的代号，解析器当时只看全局代号表，换出了 goal 的 UUID，硬过滤拿它
#: 去 `world_runtime_state` 查不到 → 一个「让世界威胁等级上升」的合法选项被判死。
GOAL = "99999999-9999-9999-9999-999999999999"


def test_resolve_is_type_aware_and_never_crosses_entity_types():
    ctx = director_context.DirectorContext()
    ctx.whitelist = {
        "character": [{"id": HERO, "label": "林越"}],
        "goal": [{"id": GOAL, "label": "第1章：灰色的告别"}],
    }
    director_context._index_handles(ctx)

    assert ctx.resolve("g1", "goal") == GOAL
    # 同一个代号，换一个实体类型就认不出——这是「跨界」，不是「写错大小写」。
    assert ctx.resolve("g1", "world") is None
    assert ctx.resolve("g1", "character") is None
    # knowledge.add 的 entity_id 就是角色 id（ENTITY_TABLE: knowledge -> characters）。
    assert ctx.resolve("c1", "knowledge") == HERO
    # 不给类型的老调用点仍走全局表。
    assert ctx.resolve("g1") == GOAL


def test_normalize_contract_keeps_world_target_without_id():
    """单例实体本来就没有 id，`{type: world}` 不能被「缺 id」过滤掉。"""
    ctx = _context()
    contract, errors = director_service._normalize_contract(
        {
            "actors": [],
            "required_knowledge": [],
            "referenced_threads": [],
            "target_entities": [{"type": "world", "id": "g3"}],
            "rule_refs": [],
        },
        ctx,
    )

    assert errors == []
    assert contract["target_entities"] == [{"type": "world", "id": ""}]
def test_normalize_contract_resolves_handles_to_real_ids():
    ctx = _context()
    contract, errors = director_service._normalize_contract(
        {
            "actors": ["c1"],
            "required_knowledge": [{"character_id": "c2", "fact_key": "k1"}],
            "referenced_threads": ["t1"],
            "target_entities": [{"type": "character", "id": "c1"}],
            "rule_refs": ["character_alive"],
        },
        ctx,
    )
    assert errors == []
    assert contract["actors"] == [HERO]
    assert contract["referenced_threads"] == [THREAD]
    assert contract["target_entities"] == [{"type": "character", "id": HERO}]
    assert contract["required_knowledge"] == [
        {"character_id": ALLY, "fact_key": "k1"}
    ]


def test_normalize_items_resolves_entity_id_by_type():
    ctx = _context()
    items = director_service._normalize_items(
        [
            {"seq": 1, "entity_type": "character", "entity_id": "c2",
             "field": "core_desire", "to_value": "离开钟楼"},
            {"seq": 2, "entity_type": "thread", "entity_id": "t1",
             "field": "progress", "to_value": 0.4},
        ],
        ctx,
    )
    assert items is not None
    assert items[0]["entity_id"] == ALLY
    assert items[1]["entity_id"] == THREAD


def test_unresolvable_id_is_kept_so_the_filter_can_reject_it():
    """认不出来的引用不能悄悄删掉——删掉等于放宽了硬过滤。"""
    ctx = _context()
    contract, _ = director_service._normalize_contract(
        {"actors": [MALFORMED], "referenced_threads": [], "target_entities": [],
         "rule_refs": ["character_alive"]},
        ctx,
    )
    assert contract["actors"] == [MALFORMED]


def test_item_with_non_row_id_is_dropped_instead_of_reaching_sql():
    """`relationship.affinity` 的 entity_id 写成角色代号，提交时会 500。

    真实输出（2026-11-14 turn 7）：`{"entity_type":"relationship","entity_id":"c1",
    "field":"affinity","to_value":-5}`。关系行按自己的 id 定位，提交路径也没有
    「按名字找回」的兜底，`WHERE id = 'c1'` 会被 asyncpg 判
    `invalid input syntax for type uuid`。丢这一条明细，别丢整次提交。
    """
    ctx = _context()
    items = director_service._normalize_items(
        [
            {"seq": 1, "entity_type": "relationship", "entity_id": "c1",
             "field": "affinity", "to_value": -5},
            {"seq": 2, "entity_type": "character", "entity_id": "c2",
             "field": "current_emotion", "to_value": {"label": "紧绷"}},
        ],
        ctx,
    )

    assert items is not None
    assert [item["entity_type"] for item in items] == ["character"]
    # 角色仍然允许「按名字找回」：标签命中的照常解析成 UUID，不会被这里丢掉。
    named = director_service._normalize_items(
        [{"seq": 1, "entity_type": "character", "entity_id": "林越",
          "field": "current_emotion", "to_value": {"label": "冷静"}}],
        ctx,
    )
    assert named and named[0]["entity_id"] == HERO


# ---------------------------------------------------------------------------
# 第二层：硬过滤不许 500
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_malformed_actor_id_is_a_violation_not_a_crash(client, project, session_factory):
    """26 字符的 id 进 SQL 会让整个请求 500；它应该只是一条违规。"""
    pid = project["project"]["id"]

    async with session_factory() as session:
        violations = await validate_action_contract(
            session,
            pid,
            {
                "actors": [MALFORMED],
                "required_knowledge": [],
                "referenced_threads": [MALFORMED],
                "target_entities": [{"type": "character", "id": MALFORMED}],
                "rule_refs": ["character_alive"],
            },
        )

    rules = {v["rule"] for v in violations}
    assert "character_alive" in rules
    assert "thread_open" in rules
    assert "entity_ref" in rules
    # 报错里保留模型原本写的东西，方便排查。
    assert any(v.get("details", {}).get("actor") == MALFORMED for v in violations)


@pytest.mark.asyncio
async def test_world_target_is_project_keyed_and_needs_no_id(client, project, session_factory):
    """`{"type":"world","id":"g3"}` 不该判「实体不存在」：world 是项目级单例。

    真实故障（2026-11-14 turn 7）：模型想让世界威胁等级上升，target_entities
    写了 world + 一个猜的代号，整条选项被 entity_ref 拦下，作者只看到 2 个选项。
    """
    pid = project["project"]["id"]

    async with session_factory() as session:
        violations = await validate_action_contract(
            session,
            pid,
            {
                "actors": [],
                "required_knowledge": [],
                "referenced_threads": [],
                "target_entities": [
                    {"type": "world", "id": "g3"},
                    {"type": "world"},
                ],
                "rule_refs": [],
            },
        )

    assert [v for v in violations if v["rule"] == "entity_ref"] == []


@pytest.mark.asyncio
async def test_non_singleton_target_without_id_is_still_a_violation(
    client, project, session_factory
):
    """放宽只针对单例：角色/线程没有 id 仍然是坏契约。"""
    pid = project["project"]["id"]

    async with session_factory() as session:
        violations = await validate_action_contract(
            session,
            pid,
            {
                "actors": [],
                "required_knowledge": [],
                "referenced_threads": [],
                "target_entities": [{"type": "character"}],
                "rule_refs": [],
            },
        )

    refs = [v for v in violations if v["rule"] == "entity_ref"]
    assert refs and refs[0]["message"] == "target entity is missing id"


@pytest.mark.asyncio
async def test_mangled_but_valid_uuid_is_also_just_a_violation(client, project, session_factory):
    """格式合法但拼错的 UUID 不会抛错，只是查不到——这条一直是好的，别退化。"""
    pid = project["project"]["id"]

    async with session_factory() as session:
        violations = await validate_action_contract(
            session, pid, {"actors": [MANGLED], "rule_refs": ["character_alive"]}
        )

    assert [v["rule"] for v in violations] == ["character_alive"]


@pytest.mark.asyncio
async def test_options_round_survives_a_malformed_id_from_the_model(
    client, project, monkeypatch
):
    """端到端：模型返回畸形 id，这一轮仍然 200，而不是 500。

    选项会被硬过滤藏起来（`passed_filter=False` 的不下发，只计 `filtered_count`），
    但**请求本身必须成功**——之前这里是 asyncpg 在绑定参数时抛错，整轮 500。
    """
    payload = _llm_payload(entity_ref=MALFORMED)
    _stub_model(monkeypatch, payload)

    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "malformed-id"},
    )
    assert res.status_code == 200, res.text

    body = res.json()
    assert body["filtered_count"] == 1, body
    assert body["options"] == []


@pytest.mark.asyncio
async def test_handle_from_the_model_produces_a_usable_option(
    client, project, monkeypatch
):
    """反过来：模型写短代号 `c1`，这一轮就必须给出可提交的选项。

    这是短代号方案真正要兑现的东西——不只是「不崩」，而是「能选」。
    """
    _stub_model(monkeypatch, _llm_payload(entity_ref="c1"))

    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    res = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "handle-id"},
    )
    assert res.status_code == 200, res.text

    body = res.json()
    assert body["filtered_count"] == 0, body
    option = next(o for o in body["options"] if o["title"] == "推进主线")

    # 契约里的 c1 已经被换成真 UUID，状态变更也指向真人。
    hero_id = body["options"][0]["predicted_delta"]["items"][0]["entity_id"]
    assert UUID_RE.fullmatch(hero_id)
    assert hero_id != "c1"
    assert option["passed_filter"] is True


@pytest.mark.asyncio
async def test_projector_rejects_a_malformed_id_before_sql(client, project, session_factory):
    """提交链路（「确认推进此步」）里同样的畸形 id 必须是 422，而不是 500。

    生成阶段挡住了，不代表提交阶段也挡住——这里曾经是 `_owned()` 把 id 原样
    绑进 `WHERE id = :eid`，asyncpg 在参数校验时抛错。
    """
    from app.core.errors import HardValidationFailed
    from app.services.state.projector import _owned

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed):
            await _owned(session, "characters", project["project"]["id"], MALFORMED)


def _llm_payload(entity_ref: str) -> dict:
    """一份最小的模型输出，所有实体引用都用 `entity_ref` 这一个值。"""
    return {
        "options": [
            {
                "type": "advance_main",
                "title": "推进主线",
                "description": "林越决定再去一次钟楼。",
                "risk_warning": "会被老周发现。",
                "scores": {"narrative_progress": 8},
                "items": [
                    {"seq": 1, "entity_type": "character", "entity_id": entity_ref,
                     "field": "core_desire", "to_value": "再上一次钟楼"}
                ],
                "action_contract": {
                    "actors": [entity_ref],
                    "required_knowledge": [],
                    "referenced_threads": [],
                    "target_entities": [],
                    "rule_refs": ["character_alive"],
                },
            }
        ]
    }


def _stub_model(monkeypatch, payload: dict) -> None:
    """替换模型调用，并让 provider 报成非 fake——否则根本不会解析模型输出。"""
    from app.services.model_gateway import GatewayResponse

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
