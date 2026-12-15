'''降级要说出「为什么」。'''

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.services import director as director_service
from app.services.model_gateway import GatewayResponse, salvage_json


def _spec(title, **extra):
    spec = {
        "type": "advance_main",
        "title": title,
        "description": "描述",
        "items": [{"seq": 1, "entity_type": "thread", "entity_id": "t1", "field": "progress", "to_value": 0.1}],
        "action_contract": {"actors": [], "required_knowledge": [], "referenced_threads": [], "target_entities": [], "rule_refs": []},
        "dramatic_intent": {},
        "source": "llm",
    }
    spec.update(extra)
    return spec



def test_salvage_json_keeps_the_complete_options():
    # 就是 turn 3 那种形状：两/一条写完了，后面又冒出一个顶层键，然后断掉。
    text = '{"options": [{"title": "A"}, {"title": "B"}, "to_value": {"entity_id": "g2"'

    assert salvage_json(text) == {"options": [{"title": "A"}, {"title": "B"}]}


def test_salvage_json_keeps_top_level_array():
    assert salvage_json('[{"title": "A"}, {"title": "B"}, "to_val') == [
        {"title": "A"},
        {"title": "B"},
    ]


def test_salvage_json_does_not_fabricate_missing_content():
    # 连一个完整成员都没有，就不能凭空造出 {} 或 []，那会变成「模型给了选项」。
    assert salvage_json("{") is None
    assert salvage_json("") is None
    assert salvage_json("模型这次只说了抱歉，没有 JSON") is None


def test_salvage_json_is_not_fooled_by_punctuation_in_strings():
    text = '{"options": [{"title": "含,逗号和:冒号"}, {"title": "乙"}'

    assert salvage_json(text) == {"options": [{"title": "含,逗号和:冒号"}, {"title": "乙"}]}


def test_llm_reason_translates_exception_types():
    assert director_service._llm_reason(TimeoutError()) == "llm_timeout"
    assert director_service._llm_reason(json.JSONDecodeError("x", "", 0)) == "llm_invalid_json"
    assert director_service._llm_reason(ConnectionError()) == "llm_unavailable"
    assert director_service._llm_reason(ValueError()) == "llm_error"
    assert director_service._llm_reason(None) == "llm_error"


def test_dropped_payload_keeps_title_and_rules():
    payload = director_service._dropped_payload(
        "灰雾中的确认仪式",
        [
            {"rule": "character_alive", "message": "c1 已死亡"},
            {"rule": "character_alive", "message": "重复"},
            {"rule": "enum_item_errors", "message": "status 非法"},
        ],
    )

    assert payload["title"] == "灰雾中的确认仪式"
    assert payload["rules"] == ["character_alive", "enum_item_errors"]
    # 原因里要能读出是「被规则拦下」，而不是模型没给。
    assert payload["reason"] == "filtered:character_alive,enum_item_errors"

@pytest.fixture
def live_model(monkeypatch):
    monkeypatch.setattr(
        director_service.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(provider="openai_compatible"),
    )


async def _open_session(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    return pid, session["id"]


def _option_payload(title: str, items, refs) -> dict:
    return {
        "options": [
            {
                "type": "advance_main",
                "title": title,
                "description": "测试用推进。",
                "items": items,
                "action_contract": {
                    "actors": [],
                    "required_knowledge": [],
                    "referenced_threads": [],
                    "target_entities": [],
                    "rule_refs": refs,
                },
                "dramatic_intent": {"dramatic_goal": "冲击力"},
            }
        ]
    }


async def _gateway_returns(
    _client, project, monkeypatch, response: GatewayResponse | None, exc: Exception | None
):
    async def fake_invoke(**_kwargs):
        if exc is not None:
            raise exc
        return response

    monkeypatch.setattr(director_service.model_gateway, "invoke", fake_invoke)
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    session_old = (await _client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    return await _client.post(
        f"/api/projects/{pid}/sessions/{session_old['id']}/options",
        headers={"X-Idempotency-Key": f"deg-{session_old['id']}"},
    )


def _gateway_response(parsed) -> GatewayResponse:
    return GatewayResponse(
        content=json.dumps(parsed, ensure_ascii=False),
        parsed_json=parsed,
        node="director",
        provider="stub",
        model="stub-v1",
        latency_ms=1,
    )


@pytest.mark.asyncio
async def test_timeout_is_surfaced_as_an_error_not_fake_options(
    client, project, live_model, monkeypatch
):
    """turn 2 的真实情形：129 秒没等到输出。作者该看到「超时」，而不是三张模板卡。"""
    response = await _gateway_returns(
        client, project, monkeypatch, None, TimeoutError("timed out after 129.0s")
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert "error" in body and "options" not in body
    assert "请重试" in body["error"]["message"]



#: 真实日志（logs/llm.jsonl 52efec08）的尾巴：一个完整的 `option` 元素之后，
#: 又冒出一个孤立的顶层键 `"to_value"`，然后断开。json.loads 整段只会说
#: 「Expecting value」。
TRUNCATED_AFTER_ONE_OPTION = (
    '[{"option": {"type": "advance_main", "title": "灰雾中的确认仪式", '
    '"description": "d", "items": [], "action_contract": {"actors": []}, '
    '"dramatic_intent": {}}},\n'
    '    "to_value": {"entity_id": "g2", "field": "status", "to_value": "active"}}\n  ]'
)


def test_salvage_keeps_the_completed_array_element():
    """被截断的批里，写完整的那一条必须是**一条**，不是它的几个字段。"""
    parsed = salvage_json(TRUNCATED_AFTER_ONE_OPTION)

    assert isinstance(parsed, list)
    assert len(parsed) == 1
    assert parsed[0]["option"]["title"] == "灰雾中的确认仪式"
    assert "to_value" not in parsed[0]["option"]


def test_salvage_returns_none_when_model_returned_nothing():
    """a841920b 那次是 129 秒空响应：救不回来就得是 None，不能造 option。"""
    assert salvage_json("") is None
    assert salvage_json("   \n  ") is None


#: 真实日志（logs/llm.jsonl b2273555，qwen3.8-27b）的精简版：3 套选项写全了，
#: 但模型在**每个非末项**后面都把 `{"options": [...]}` 的外层对象闭合了一次。
#: json.loads 在第一个多余 `}` 就报 `Expecting ',' delimiter`，后面的两套
#: 明明完整却被前缀裁剪丢掉。这段字符串就是那次「要 3 套只出 1 套」的原文骨架。
EXTRA_BRACE_PER_OPTION = (
    '{"options": ['
    '{"type": "advance_main", "title": "沙漏印记与复原的水壶", '
    '"items": [{"seq": 1, "field": "progress", "to_value": 0.15}]}},'
    '{"type": "conflict_escalation", "title": "清点行囊：黑水与空弹匣", '
    '"items": [{"seq": 1, "field": "progress", "to_value": 0.2}]}},'
    '{"type": "character_growth", "title": "最后的玩笑与未寄出的信", '
    '"items": [{"seq": 1, "field": "progress", "to_value": 0.25}]}'
    "]}"  # 注意：第一、二套后面各多一个 `}`（`}},` 而不是 `},`）
)


def test_salvage_repairs_the_extra_brace_after_each_option():
    """多补的 `}` 是结构错，不是内容：补回括号就该读到 3 套，而不是 1 套。"""
    parsed = salvage_json(EXTRA_BRACE_PER_OPTION)

    assert isinstance(parsed, dict)
    titles = [item["title"] for item in parsed["options"]]
    assert titles == ["沙漏印记与复原的水壶", "清点行囊：黑水与空弹匣", "最后的玩笑与未寄出的信"]


def test_salvage_inserts_a_missing_comma_between_array_items():
    """另一种同类退化：元素之间漏了逗号。规则是插逗号，不是丢元素。"""
    parsed = salvage_json('{"options": [{"title": "甲"}{"title": "乙"}]}')

    assert parsed == {"options": [{"title": "甲"}, {"title": "乙"}]}


def test_repair_leaves_brackets_inside_strings_alone():
    """标题里带 `}}]` 时，修结构不能把它当括号删掉。"""
    parsed = salvage_json('{"options": [{"title": "含}}]符号的标题"}]')

    assert parsed == {"options": [{"title": "含}}]符号的标题"}]}


def test_repair_does_not_invent_the_missing_tail():
    """结构修不出来就是 None；能救的只有**写完整**的那一条，不许补成空对象。"""
    assert salvage_json('{"options": [') is None
    assert salvage_json('{"options": [{"title": "甲"},') == {"options": [{"title": "甲"}]}


def test_partial_notice_separates_repaired_from_short():
    """「修坏了」和「模型只写了一个」要给作者不同的说法。"""
    short = director_service._partial_dropped(1, False)
    repaired = director_service._partial_dropped(1, True)

    assert short["reason"] == repaired["reason"] == "llm_output_partial"
    assert short["recovered"] == 1
    assert short["expected"] == director_service.MAX_OPTIONS
    assert "只交回 1/" in short["detail"]
    assert "结构损坏" in repaired["detail"]
    # 重试时只问 1 个，期望值要跟着变——否则「1/3」会变成误报。
    assert director_service._partial_dropped(0, False, 1)["expected"] == 1


#: 真实输出（2026-11-14 turn 10）的形状：items 被写成「键,值,键,值」平铺串，
#: 对象的大括号也被引号包成了字符串。整批 17KB，一条能用的对象都没有。
FLAT_STREAM_OPTION = {
    "type": "advance_main",
    "title": "灰白据点：回溯能力的初次确认",
    "description": "在好友牺牲前的一小时确认能力",
    "items": ["{", "seq", 2, "entity_type", "character", "entity_id", "c2", "field", "plugin_data.current_time"],
    "action_contract": None,
}

#: 重试时应当能拿到的最小可用方案（entity_id 交给上下文按主角兜底）。
USABLE_OPTION = {
    "type": "advance_main",
    "title": "重试后拿到的方案",
    "description": "确认回溯能力并整理装备。",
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
}


async def _post_options_with_sequence(client, project, monkeypatch, sequence):
    """按顺序返回若干批次，并记录每次请求的 prompt。"""
    prompts: list[str] = []

    async def fake_invoke(**kwargs):
        prompts.append(kwargs["messages"][-1]["content"])
        parsed = sequence[len(prompts) - 1]
        return _gateway_response(parsed)

    monkeypatch.setattr(director_service.model_gateway, "invoke", fake_invoke)
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    session_old = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    response = await client.post(
        f"/api/projects/{pid}/sessions/{session_old['id']}/options",
        headers={"X-Idempotency-Key": f"retry-{session_old['id']}"},
    )
    return response, prompts


@pytest.mark.asyncio
async def test_unusable_batch_is_retried_once_with_a_smaller_ask(
    client, project, live_model, monkeypatch
):
    """整批写崩时再问一次，只要 1 个方案——别直接退回模板。"""
    response, prompts = await _post_options_with_sequence(
        client,
        project,
        monkeypatch,
        [{"options": [FLAT_STREAM_OPTION]}, {"options": [USABLE_OPTION]}],
    )
    body = response.json()

    assert response.status_code == 200, response.text
    assert len(prompts) == 2, prompts
    assert "请构思 1 个剧情选项" in prompts[1]
    assert "键值平铺串" in prompts[1]
    # 成功的一轮没有「降级」这种状态：要么是模型给的选项，要么报错。
    assert "degraded" not in body and "degrade_reason" not in body
    assert [option["title"] for option in body["options"]] == ["重试后拿到的方案"]


@pytest.mark.asyncio
async def test_two_unusable_batches_say_the_model_wrote_garbage(
    client, project, live_model, monkeypatch
):
    """两次都不成形：原因要写成「写崩了」，不能写成「返回了空内容」。"""
    response, prompts = await _post_options_with_sequence(
        client,
        project,
        monkeypatch,
        [{"options": [FLAT_STREAM_OPTION]}, {"options": [FLAT_STREAM_OPTION]}],
    )

    assert len(prompts) == 2
    # 两次都不成形 → 报错让作者重试，不再拿规则模板选项顶上。
    assert response.status_code == 422, response.text
    body = response.json()
    assert "options" not in body
    # 报错文案说人话（不是 slug）：作者要能直接看懂这次是「写崩了」
    assert "写崩了" in body["error"]["message"]
    assert "llm_unusable_options" not in body["error"]["message"]

