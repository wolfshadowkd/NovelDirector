"""开局包合并为**一次**模型调用：最小骨架 + Genesis 同出一份 JSON。

为什么要这组用例：

* 旧流程两次调用（骨架 → 照骨架推 t=0），骨架里真正被 Genesis 消费的只有
  「t=0 在场的人」与「开局地点」。合并之后如果还按「完整骨架」去要求，
  第 4 步会被自己刚生成的最小骨架卡死；如果扩写不能新增规则与体系，
  Bible 就永远长不出 rules / power_systems。这两条都是静默失败——
  页面能打开，只是内容永远缺一块，所以必须有回归。
"""

from __future__ import annotations

import unittest.mock as mock

import pytest

from app.services import bible_pipeline as bp

from .test_architecture_v2 import (
    _kernel,
    _opening_pack_payload,
    _t0_shot,
    _with_opening_pack,
)


def _wave1_payload() -> dict:
    """wave1 在最小骨架上应当能补出规则与体系（骨架里这两块是空的）。"""
    return {
        "worlds": [],
        "rules": [],
        "power_systems": [],
        "new_rules": [
            {
                "rule_id": "rule_blackfog",
                "name": "黑雾畏声",
                "domain": "supernatural",
                "statement": "黑雾会被持续的人声逼退，声停即回涌。",
                "scope": "universal",
                "limitations": ["只有活人的声音有效，录音无效"],
                "conditions": ["钟声连续响过三下"],
                "effects": ["三丈内的黑雾退到街口"],
            }
        ],
        "new_power_systems": [
            {
                "system_id": "sys_lantern",
                "name": "守灯术",
                "category": "special_ability",
                "core_mechanic": "以自身记忆为燃料点亮灯芯，灯亮则黑雾不近。",
                "benefits_or_uses": ["短时间照亮一条街"],
                "limitations_and_costs": ["每点一次忘掉一段具体记忆"],
                "hard_rules": ["灯灭之前不能离开灯座"],
                "related_rule_ids": ["rule_blackfog"],
            }
        ],
    }


@pytest.mark.asyncio
async def test_opening_pack_makes_one_model_call_and_persists_minimal_skeleton(
    project, session_factory
):
    """一次调用同时拿到骨架与 t=0；骨架只落 t=0 那一小块，且停在 blueprint_ready。"""
    project_id = project["project"]["id"]
    calls: list[str] = []

    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _with_opening_pack(calls=calls)):
            pack = await bp.generate_opening_pack(session, project_id, ctx)

    assert calls == ["opening_pack"], f"开局包应当只调一次模型，实际：{calls}"

    aggregate = pack["aggregate"]
    assert aggregate is not None
    assert aggregate.lifecycle_status == "blueprint_ready", (
        "最小骨架不该被当成已扩写：那样第 5 步不会给出扩写入口"
    )
    assert [c.character_id for c in aggregate.characters] == ["char_mc", "char_butler"]
    assert [loc.location_id for loc in aggregate.locations] == ["loc_clocktower", "loc_pier"]
    # 上位接口以 inactive 落库：后续压力从它来，但它此刻不在场。
    assert [(f.faction_id, f.stage) for f in aggregate.factions] == [
        ("fac_fog_tide", "inactive")
    ]
    # 最小骨架不为了填表而编：这两块留空，等第 5 步扩写补。
    assert aggregate.rules == []
    assert aggregate.power_systems == []

    # Genesis 那半边原样交回调用方，由它编译（不在这里落库）。
    genesis = pack["genesis_payload"]
    assert genesis["starting_location"]["location_id"] == "loc_clocktower"
    assert [c["character_id"] for c in genesis["character_states"]] == [
        "char_mc",
        "char_butler",
    ]
    assert pack["problems"] == [], pack["problems"]


@pytest.mark.asyncio
async def test_expansion_can_create_rules_and_power_systems_from_a_minimal_skeleton(
    project, session_factory
):
    """骨架里没有 rules / power_systems 时，wave1 必须能把它们建出来。

    回归：wave1 的旧提示词写着「骨架里没有体系就直接返回 []」，而落库只走
    `upsert_entities`（只改已有行）。最小骨架合并之后，这等于规则与体系永远
    为空——闸门报「核心机制需要 power_systems」，作者却怎么重试都补不出来。
    """
    project_id = project["project"]["id"]
    payload = _wave1_payload()

    async def _ask(**kwargs):
        from app.services.model_gateway import GatewayResponse

        return GatewayResponse(
            content="",
            parsed_json=payload,
            node=str(kwargs.get("node") or "bible_expand_wave1"),
            provider="fake",
            model="fake-wave1",
            latency_ms=0,
        )

    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _with_opening_pack()):
            await bp.generate_opening_pack(session, project_id, ctx)

        with mock.patch.object(bp, "_ask", _ask):
            aggregate, result = await bp.expand_bible(
                session, project_id, ctx, waves=("wave1",)
            )

    assert "wave1" in result["waves"]
    assert [r.rule_id for r in aggregate.rules] == ["rule_blackfog"]
    assert [s.system_id for s in aggregate.power_systems] == ["sys_lantern"]
    # 引用要落在真实存在的规则上，不能因为「刚创建」被误删。
    assert aggregate.power_systems[0].related_rule_ids == ["rule_blackfog"]


@pytest.mark.asyncio
async def test_wave_schema_accepts_creation_blocks_for_every_wave():
    """每一波的新增区块都要进 Schema，否则模型根本不会输出 `new_*`。"""
    for wave, blocks in bp.WAVE_CREATION_BLOCKS.items():
        schema = bp._wave_schema(wave)
        for field in blocks:
            assert field in schema["properties"], f"{wave} 缺少 {field}"
            assert field in schema["required"], f"{wave} 的 {field} 没有被要求输出"


def test_only_wave1_may_create_entities():
    """结构层扩写不再造人物 / 地点 / 势力 / 道具。

    开局状态（Genesis / 开局包）已经把"书里现在有谁、在哪、手里有什么"定下来了。
    扩写再造一批只会让 Bible 里多出这一章根本用不到的人——实测一个三章的书：
    wave2b 造了 3 个地点 + 2 件道具 + 1 个势力，这一章一个都没碰到，Bible 却从
    3 个地点变成 6 个，界面上的"已补"也跟着提前推满。

    真正需要新实体时走正文里的即兴命名 + 定稿回流（`emergent_named_entities`），
    那条路上的实体是**用过**的，不是猜的。
    """
    assert set(bp.WAVE_CREATION_BLOCKS) == {"wave1"}
    assert set(bp.WAVE_CREATION_BLOCKS["wave1"]) == {"new_rules", "new_power_systems"}


def test_new_entity_order_respects_references():
    """规则先于体系、人物先于关系、地点先于势力：被引用者先写。"""
    order = bp._NEW_ENTITY_ORDER
    assert order.index("rules") < order.index("power_systems")
    assert order.index("characters") < order.index("relationships")
    assert order.index("locations") < order.index("factions")


def test_empty_answer_is_only_an_answer_when_there_was_nothing_to_expand():
    """模型回 `[]` 什么时候算答案、什么时候算没写完，取决于库里有没有实体。

    骨架合并之后 `rules` / `mysteries` 经常是空的：这时回 `[]` 是「这本书没有
    这套规则」，必须收下，否则 `module_status` 永远停在 blueprint，前端一直显示
    「补齐剩余扩写」，作者点多少次都过不去。反过来，库里已有实体却回 `[]`，
    只说明这一路没写出来，要留给重试。
    """
    from app.schemas.bible_v3 import BibleAggregate, BibleRule

    bare = BibleAggregate(id="b1", project_id="p1")
    assert bp._empty_answer_status("rules", bare) == "not_applicable"
    assert bp._empty_answer_status("mysteries", bare) == "not_applicable"

    with_rule = BibleAggregate(
        id="b1", project_id="p1", rules=[BibleRule(rule_id="rule_1", name="黑雾畏声")]
    )
    assert bp._empty_answer_status("rules", with_rule) is None


@pytest.mark.asyncio
async def test_wave1_with_nothing_to_expand_does_not_leave_the_bible_stuck(
    project, session_factory
):
    """最小骨架 + wave1 全空：规则与体系要落到 `not_applicable`，不能卡在 blueprint。"""
    from app.services.model_gateway import GatewayResponse

    project_id = project["project"]["id"]
    empty_wave1 = {
        "worlds": [],
        "rules": [],
        "power_systems": [],
        "new_rules": [],
        "new_power_systems": [],
    }

    async def _ask(**kwargs):
        return GatewayResponse(
            content="",
            parsed_json=empty_wave1,
            node="bible_expand_wave1",
            provider="fake",
            model="fake-wave1",
            latency_ms=0,
        )

    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _with_opening_pack()):
            await bp.generate_opening_pack(session, project_id, ctx)
        with mock.patch.object(bp, "_ask", _ask):
            aggregate, _ = await bp.expand_bible(
                session, project_id, ctx, waves=("wave1",)
            )

    statuses = dict(aggregate.module_status)
    assert statuses["rules"] == "not_applicable", statuses
    assert statuses["power_systems"] == "not_applicable", statuses
    # 世界已经有内容但还没扩写：这一波仍然值得重跑，不该被一起标成完成。
    assert statuses["worlds"] == "blueprint", statuses


def test_opening_pack_prompt_states_the_single_call_contract():
    """提示词必须明确「一次输出 bible 与 genesis」，否则模型会只交一半。"""
    prompt = bp.opening_pack_system_prompt()
    assert '"bible"' in prompt
    assert '"genesis"' in prompt
    assert "最小 Bible 骨架" in prompt
    # t=0 在场者与「已声明但未登台」分开写，后者只从原始创意抽取
    assert "stage='active'" in prompt
    assert "stage='inactive'" in prompt
    assert "原始创意" in prompt
    # 影子上的位接口必须登记，否则第一关打完没有后续压力来源
    assert "影子上的位接口" in prompt
    assert "严禁为了填满模块而编造" in prompt
    # 命名归属：Kernel 不给人名/地名/势力名，本阶段是全书第一次命名
    assert "不给人名、地名、势力名" in prompt
    assert "第一次命名" in prompt


@pytest.mark.asyncio
async def test_missing_genesis_half_is_reported_not_silently_empty(project, session_factory):
    """模型只交了 bible 时，要明确报「没有初始状态」，不能当成功。"""
    from app.services.model_gateway import GatewayResponse

    project_id = project["project"]["id"]
    half = {"bible": _opening_pack_payload()["bible"]}

    async def _ask(**kwargs):
        return GatewayResponse(
            content="",
            parsed_json=half,
            node="opening_pack",
            provider="fake",
            model="fake",
            latency_ms=0,
        )

    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _ask):
            pack = await bp.generate_opening_pack(session, project_id, ctx)

    assert pack["genesis_payload"] == {}
    assert any("初始状态" in p for p in pack["problems"]), pack["problems"]


def test_t0_shot_is_still_the_only_input(project):
    """开局包不改输入契约：作者选的就是一张 t=0 卡。"""
    shot = _t0_shot()
    assert shot["option_id"] == "A"
    assert "preview" in shot


def test_opening_pack_envelope_validator_rejects_half_a_pack():
    """只交了 bible（或 genesis 被截断成半个对象）不算成功，网关会带错重试。"""
    with pytest.raises(ValueError, match="bible"):
        bp._validate_opening_pack({"genesis": {"world_conditions": ["a", "b"]}})
    with pytest.raises(ValueError, match="genesis"):
        bp._validate_opening_pack({"bible": {"worlds": []}})
    with pytest.raises(ValueError, match="JSON 对象"):
        bp._validate_opening_pack(["bible"])

    payload = _opening_pack_payload()
    assert bp._validate_opening_pack(payload) is payload


def test_opening_pack_is_registered_under_its_own_title():
    """日志标题表要有 `opening_pack`，否则回放旧日志会露出 `OPENING_PACK`。"""
    from app.core.logging import NODE_DEFAULT_TASK_NAMES

    assert NODE_DEFAULT_TASK_NAMES["opening_pack"] == "生成开局舞台"


@pytest.mark.asyncio
async def test_opening_pack_turns_thinking_on_and_keeps_a_validator(project, session_factory):
    """思考打开、预算放宽、结构化输出交给 schema_validator 兜住。

    思考与 `response_format` 在该服务上互斥：开了思考就收不到 json_object 遮罩，
    所以必须有一个校验器让网关能「解析失败 → 带错误重试」，否则一次坏输出就是
    一次手动重试。
    """
    from app.services.model_gateway import GatewayResponse

    project_id = project["project"]["id"]
    payload = _opening_pack_payload()
    captured: dict = {}

    async def _ask(**kwargs):
        captured.update(kwargs)
        return GatewayResponse(
            content="",
            parsed_json=payload,
            node="opening_pack",
            provider="fake",
            model="fake",
            latency_ms=0,
        )

    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _ask):
            await bp.generate_opening_pack(session, project_id, ctx)

    assert captured["task"] == "生成开局舞台"
    # `_ask` 的默认值是 False：不传就等于开思考。
    assert captured.get("no_think") is not True, "开局包要开思考：一致性比 40 秒更值钱"
    assert captured["max_tokens"] >= 16384, "思考 token 也算在输出预算里"
    assert captured["schema_validator"] is bp._validate_opening_pack


def test_minimal_skeleton_passes_the_blueprint_gate_but_not_the_full_one():
    """最小骨架要能过第 4 步（Genesis）的闸门，但过不了第 5 步（终审）。

    回归：`factions 为空` 与「核心机制需要 power_systems」原本是无条件 blocking。
    合并成一次调用之后，这两块要到第 5 步扩写才补，用它们拦第 4 步等于让作者
    被自己刚生成的最小骨架卡死——而 Genesis 根本不消费这两块。
    """
    from app.services.quality.bible_gate import (
        check_bible_blueprint_report,
        check_bible_report,
    )

    bible = _opening_pack_payload()["bible"]
    kernel = _kernel()
    # 时间回溯类内核会触发「必须有 power_systems」这一条。
    kernel = {
        **kernel,
        "story_identity": {
            **kernel["story_identity"],
            "narrative_mechanisms": ["时间回溯"],
        },
    }

    blueprint = check_bible_blueprint_report(bible, kernel)
    assert blueprint.ok, blueprint.blocking
    assert any("power_systems" in w for w in blueprint.advisory)
    assert any("factions" in w for w in blueprint.advisory)

    full = check_bible_report(bible, kernel)
    assert not full.ok, "终审仍然必须拦住没补规则、体系与势力的骨架"
    assert any("power_systems" in b for b in full.blocking)
    assert any("factions" in b for b in full.blocking)
    assert any("少于 3 个" in b for b in full.blocking)

