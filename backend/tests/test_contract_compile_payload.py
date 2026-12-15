"""契约编译的「模型输出收编」：形状、来源引用、失败原因。

这些用例全部来自实测：本地模型（Qwen3.6-35B + omlx）在长 system prompt 下
会给出四种「差一点」的返回，全都不是合法契约文档，但都包含正确答案。
把它们当错误退回，作者看到的就是「契约生成失败」，而模型其实已经写完了。

同样重要的是**引用**：模型写 `world.setting`、`characters[0]`、
`novel.knowledge_boundaries`——意思完全正确，只是没有我们的前缀约定。
一律判成「引用了不存在的字段」，等于让正确输出永远过不了校验。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services import contract_constitution as cc

KERNEL = {
    "story_premise": "守夜人想用怀表找回妹妹。",
    "narrative_engine": {"core_mechanism": "回溯试错"},
}

BIBLE = {
    "world": {"setting": {"value": "末世废土"}},
    "characters": [{"stable_traits": {"value": "执着"}}],
    "knowledge_boundaries": {"protagonist_knowledge": {"value": "只知道手表能回溯"}},
}


def _rule(**over) -> dict:
    base = {
        "rule_id": "CR-001",
        "category": "world_fact",
        "rule_type": "hard",
        "severity": "warning",
        "statement": "手表必须能回溯一小时。",
        "scope": "全书",
        "condition": None,
        "source_refs": ["bible.world.setting"],
        "status": "proposed",
        "source": "derived",
        "validation": {"method": "semantic", "criterion": "出现不可回溯的手表即违反"},
    }
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# 输出形状：四种实测返回都要能收敛
# ---------------------------------------------------------------------------
def test_documented_object_is_accepted():
    payload = cc._coerce_payload({"contract_version": "0.1", "rules": [_rule()]})
    assert payload is not None
    assert len(payload["rules"]) == 1


def test_bare_rule_array_is_wrapped():
    """实测：模型只给规则数组，把 rules 这一层丢了。"""
    payload = cc._coerce_payload([_rule(), _rule(rule_id="CR-002")])
    assert payload is not None
    assert [r["rule_id"] for r in payload["rules"]] == ["CR-001", "CR-002"]


def test_content_block_array_is_unwrapped():
    """实测：`[{"type":"text","text":"{...}"}]`，正文在 text 里。"""
    inner = '{"contract_version": "0.1", "rules": [{"statement": "x"}]}'
    payload = cc._coerce_payload([{"type": "text", "text": inner}])
    assert payload is not None
    assert payload["rules"][0]["statement"] == "x"


def test_content_block_with_rule_array_is_unwrapped():
    inner = '[{"rule_id": "CR-009", "statement": "y"}]'
    payload = cc._coerce_payload([{"type": "text", "text": inner}])
    assert payload is not None
    assert payload["rules"][0]["rule_id"] == "CR-009"


def test_outer_wrapper_is_peeled():
    payload = cc._coerce_payload({"contract": {"rules": [_rule()]}})
    assert payload is not None
    assert len(payload["rules"]) == 1


def test_json_string_is_parsed():
    payload = cc._coerce_payload('{"rules": [{"statement": "z"}]}')
    assert payload is not None
    assert payload["rules"][0]["statement"] == "z"


def test_garbage_returns_none():
    """`[1.0]`、`[2025]` 这种实测噪声必须返回 None，交给重试。"""
    assert cc._coerce_payload("[1.0]") is None
    assert cc._coerce_payload("") is None
    assert cc._coerce_payload(None) is None


# ---------------------------------------------------------------------------
# 来源引用：模型不按我们的前缀约定写
# ---------------------------------------------------------------------------
def test_bare_ref_is_resolved_against_bible():
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref("world.setting", kp, bp) == "bible.world.setting"


def test_bare_ref_prefers_kernel_when_it_exists_there():
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert (
        cc._resolve_ref("narrative_engine.core_mechanism", kp, bp)
        == "kernel.narrative_engine.core_mechanism"
    )


def test_array_index_is_stripped():
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref("characters[0].stable_traits", kp, bp) == "bible.characters.stable_traits"


def test_novel_prefix_is_an_alias_for_bible():
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert (
        cc._resolve_ref("novel.knowledge_boundaries.protagonist_knowledge", kp, bp)
        == "bible.knowledge_boundaries.protagonist_knowledge"
    )


def test_unknown_ref_is_left_alone_so_it_can_be_reported():
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref("bible.nonsense", kp, bp) == "bible.nonsense"


def test_document_refs_are_rewritten_in_place():
    document, _ = cc.normalize_contract(
        {"rules": [_rule(source_refs=["world.setting", "narrative_engine.core_mechanism"])]}
    )
    cc._resolve_source_refs(document, cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE))
    assert document["rules"][0]["source_refs"] == [
        "bible.world.setting",
        "kernel.narrative_engine.core_mechanism",
    ]


# ---------------------------------------------------------------------------
# 提示词：形状约束必须在用户消息末尾
# ---------------------------------------------------------------------------
def test_output_shape_tail_forbids_arrays():
    tail = cc._OUTPUT_SHAPE_TAIL
    assert "不要数组" in tail
    assert '"rules"' in tail


def test_prompt_ends_with_the_shape_constraint():
    """位置是有讲究的：放在 system prompt 里模型会忘，放末尾才稳。"""
    from inspect import getsource

    source = getsource(cc.compile_kernel_to_contract)
    assert "_OUTPUT_SHAPE_TAIL" in source
    assert "response_format=None" in source, (
        "本地模型的 json_object 语法约束会把长输出卡死（finish_reason=length、正文为空）"
    )


@pytest.mark.parametrize(
    "raw_ref,expected_prefix",
    [
        ("world.setting", "bible."),
        ("novel.world.setting", "bible."),
        ("kernel.story_premise", "kernel."),
        ("story_premise", "kernel."),
    ],
)
def test_ref_prefix_resolution_table(raw_ref, expected_prefix):
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref(raw_ref, kp, bp).startswith(expected_prefix)


def test_document_name_prefix_is_dropped():
    """实测第二轮：模型把 Bible 写成 `novel_bible.`。别名枚举不完，按首段判断。"""
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref("novel_bible.world.setting", kp, bp) == "bible.world.setting"
    assert (
        cc._resolve_ref("novel_bible.knowledge_boundaries", kp, bp)
        == "bible.knowledge_boundaries"
    )


def test_prefix_drop_does_not_break_kernel_refs():
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert (
        cc._resolve_ref("novel_bible.narrative_engine.core_mechanism", kp, bp)
        == "kernel.narrative_engine.core_mechanism"
    )


def test_repeated_document_prefix_is_dropped():
    """实测第三轮：`world.world.setting`、`world.characters`——模型把根节点也当前缀。"""
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref("world.world.setting", kp, bp) == "bible.world.setting"
    assert cc._resolve_ref("world.characters", kp, bp) == "bible.characters"
    assert (
        cc._resolve_ref("world.knowledge_boundaries", kp, bp)
        == "bible.knowledge_boundaries"
    )


def test_longest_match_wins():
    """`world.setting` 必须落成 bible.world.setting，不能被降级成 bible.setting。"""
    kp, bp = cc.kernel_paths(KERNEL), cc.bible_paths(BIBLE)
    assert cc._resolve_ref("world.setting", kp, bp) == "bible.world.setting"


# ---------------------------------------------------------------------------
# 路由：路径里必须有 project_id
# ---------------------------------------------------------------------------
def test_compile_route_carries_project_id_in_the_path():
    """曾经写成 `@router.post("/contract/baseline")`，project_id 掉进了查询参数，
    于是前端调 `/projects/{id}/contract/baseline` 永远 404——而接口「看起来」是好的。
    """
    from app.main import app

    # 这一版 FastAPI 的 `include_router` 是惰性的（`_IncludedRouter`），
    # `app.routes` 里看不到子路由的 path——用 openapi() 触发一次真正的展开。
    paths = set(app.openapi()["paths"])
    assert "/api/projects/{project_id}/contract/baseline" in paths
    assert "/api/contract/baseline" not in paths


# ---------------------------------------------------------------------------
# 文风护栏闸：缺 style_and_tone_guard 必须重试，两次都缺直接报错
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_a_contract_without_style_guard_sends_it_back_then_raises(
    client, project, session_factory, monkeypatch
):
    """模型输出缺 style_and_tone_guard → 带指令重试一次；两次都缺 → 报错。

    真实故障（2026-12-15 14:25:55）：契约编译的原始输出 13201 字符里没有
    `style_and_tone_guard` 键，编译与确认都没拦住，运行时只打 WARNING。
    """
    from app.services.arch_v2 import contract_constitution
    from app.services.model_gateway import GatewayResponse

    calls: list[str] = []

    async def fake_chat_completion(**kwargs):
        calls.append(kwargs["messages"][-1]["content"])
        return GatewayResponse(
            content="{}",
            parsed_json={
                "narrative_constraints": {
                    "identity": [{"rule": "保持基调", "level": "principle", "source": "kernel"}]
                }
            },
            node="contract",
            provider="openai_compatible",
            model="m",
            latency_ms=1,
        )

    monkeypatch.setattr(
        "app.services.model_gateway.model_gateway.chat_completion",
        fake_chat_completion,
    )
    # conftest 默认把 provider 设成 fake；这条测的是真实模型路径。
    monkeypatch.setattr(
        "app.services.arch_v2.contract_constitution.model_config_manager.get_config",
        lambda: type("C", (), {"provider": "openai_compatible"})(),
    )

    async with session_factory() as session:
        with pytest.raises(Exception) as excinfo:
            await contract_constitution.compile_contract(
                session,
                project["project"]["id"],
                kernel={
                    "story_identity": {
                        "narrative_tone": ["冷峻"],
                        "primary_genre": "末世",
                        "title": "雾港",
                    }
                },
                bible={},
                genesis={},
                persist=False,
            )

    assert len(calls) == 2, "第一次缺护栏后必须带指令重试一次"
    assert "style_and_tone_guard" in calls[1]
    assert "tone_rules" in calls[1]
    assert "文风护栏" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_contract_with_style_guard_is_kept(
    client, project, session_factory, monkeypatch
):
    """模型给了合规护栏，它必须原样留在落库文档里（以前整块被丢掉）。"""
    from app.services.arch_v2 import contract_constitution
    from app.services.model_gateway import GatewayResponse

    async def fake_chat_completion(**kwargs):
        return GatewayResponse(
            content="{}",
            parsed_json={
                "narrative_constraints": {
                    "identity": [{"rule": "保持基调", "level": "principle", "source": "kernel"}]
                },
                "style_and_tone_guard": {
                    "tone_rules": ["冷峻克制，短句收束"],
                    "banned_jargon_or_cliches": ["恐怖如斯"],
                },
            },
            node="contract",
            provider="openai_compatible",
            model="m",
            latency_ms=1,
        )

    monkeypatch.setattr(
        "app.services.model_gateway.model_gateway.chat_completion",
        fake_chat_completion,
    )
    monkeypatch.setattr(
        "app.services.arch_v2.contract_constitution.model_config_manager.get_config",
        lambda: type("C", (), {"provider": "openai_compatible"})(),
    )

    async with session_factory() as session:
        result = await contract_constitution.compile_contract(
            session,
            project["project"]["id"],
            kernel={
                "story_identity": {
                    "narrative_tone": ["冷峻"],
                    "primary_genre": "末世",
                    "title": "雾港",
                }
            },
            bible={},
            genesis={},
            persist=False,
        )
    guard = result["contract"]["style_and_tone_guard"]
    assert guard["tone_rules"] == ["冷峻克制，短句收束"]
    assert guard["banned_jargon_or_cliches"] == ["恐怖如斯"]
