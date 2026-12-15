"""评审 §2.2：Director 的 prompt 曾经「五次调用字节相同」。

证据是日志里 5 条 `node=director` 的 `messages` md5 都是 `96af8988`，中间还夹了
一次状态提交。原因是 prompt 只有「角色名(role)」和「线名」，没有任何状态值——
模型看不到上一轮改了什么，只能重新抽卡，「下一轮选项由新状态驱动」在结构上
根本不可能成立。

这些用例锁住 `director_context` 的两条不变量：

1. prompt 里必须带状态（主角目标/情绪、剧情线进度、实体 ID 白名单）；
2. 状态一变，prompt 的 md5 必变（本轮提交的摘要要出现在下一轮 prompt 里）。
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

import app.services.director as director_service
from app.services import fake_llm
from app.services.model_gateway import GatewayResponse


def _digest(call: dict) -> str:
    blob = json.dumps(call["messages"], ensure_ascii=False, sort_keys=True)
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


def _user_text(call: dict) -> str:
    return "\n".join(
        m["content"] for m in call["messages"] if m["role"] == "user"
    )


@pytest.fixture
def prompt_spy(monkeypatch):
    """截获每一次模型调用的 messages，同时不真的出网。

    provider 必须报成非 fake，否则 `generate_options` 会直接走规则模板、根本不
    构造 Director prompt（那样测的就不是 prompt 了）。这里把 `invoke` 整个换掉，
    所以没有任何网络请求。
    """
    captured: list[dict] = []

    async def fake_invoke(*, node, messages, **kwargs):
        captured.append({"node": node, "messages": messages})
        if node == "director":
            # 给一条结构完整的选项：真实 provider 拿不到可用选项会直接 422，
            # 而这条用例测的是 prompt 内容，不是降级路径。
            parsed = {
                "options": [
                    {
                        "type": "advance_main",
                        "title": "去面馆打听钟声",
                        "description": "测试用推进。",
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
        else:
            parsed = fake_llm.custom_delta("林昭去面馆打听昨晚的钟声", {}, "chapter")
        return GatewayResponse(
            content=json.dumps(parsed, ensure_ascii=False),
            parsed_json=parsed,
            node=node,
            provider="stub",
            model="stub-v1",
            latency_ms=1,
        )

    monkeypatch.setattr(director_service.model_gateway, "invoke", fake_invoke)
    monkeypatch.setattr(
        director_service.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(provider="openai_compatible"),
    )
    return captured


def _last(captured: list[dict], node: str) -> dict:
    for call in reversed(captured):
        if call["node"] == node:
            return call
    raise AssertionError(f"no {node} call captured; saw {[c['node'] for c in captured]}")


@pytest.mark.asyncio
async def test_director_prompt_carries_state_and_changes_after_commit(
    client, project, prompt_spy
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    hero = next(c for c in state["characters"] if c["role"] == "protagonist")

    ds = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()

    first = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "round-1"},
    )
    assert first.status_code == 200, first.text
    prompt_a = _last(prompt_spy, "director")
    text_a = _user_text(prompt_a)

    # 1) prompt 里有状态，不只是名字。
    assert hero["name"] in text_a
    assert "【主角】" in text_a and "核心欲望=" in text_a
    assert "【实体白名单】" in text_a
    # 白名单给的是短代号，不是 UUID：模型逐字复制 36 位 UUID 不可靠，实测会把
    # 两个 id 的前后半段拼在一起，拼出来的东西进 SQL 就 500（2026-11-01）。
    assert f"{hero['name']}=c" in text_a
    assert hero["id"] not in text_a
    # 第一轮还没有提交过任何 delta。
    assert "【最近几轮已提交】" not in text_a

    # 2) 提交一次，状态变化。
    committed_text = "林昭去面馆打听昨晚的钟声"
    custom = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/custom",
        json={"text": committed_text},
        headers={"X-Idempotency-Key": "round-1-custom"},
    )
    assert custom.status_code == 200, custom.text
    assert custom.json()["commit"]["state_version"] == 1

    second = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "round-2"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["round_no"] == 2
    prompt_b = _last(prompt_spy, "director")
    text_b = _user_text(prompt_b)

    # 3) 关键断言：md5 变了，而且变的原因是「上一轮提交」进了上下文。
    assert _digest(prompt_a) != _digest(prompt_b)
    assert "【最近几轮已提交】" in text_b
    assert committed_text in text_b
    assert committed_text not in text_a
    # 上一批选项标题也带上了，避免重复给同样的方案。
    assert "【上一批选项（不要重复给出同样的方案）】" in text_b

    # 4) 自定义推进走同一份上下文（同一个 build），不是另一套空气。
    extractor = _last(prompt_spy, "delta_extractor")
    extractor_text = _user_text(extractor)
    assert "【主角】" in extractor_text
    assert f"{hero['name']}=c" in extractor_text
    assert hero["id"] not in extractor_text
    assert "【允许的 entity_type.field 组合】" in extractor_text


@pytest.mark.asyncio
async def test_replaying_the_same_round_does_not_rebuild_the_prompt(
    client, project, prompt_spy
):
    """同一 idempotency_key 重放要返回同一批选项，且不再花一次模型调用。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()

    first = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "same-round"},
    )
    assert first.status_code == 200, first.text
    calls_after_first = len([c for c in prompt_spy if c["node"] == "director"])
    # stub 交回 `{"options": []}` → 零可用选项会触发一次「只要 1 个方案」的重试，
    # 所以第一轮可能是 2 次调用。这条测试关心的是**重放不再调用**，不是次数。
    assert calls_after_first >= 1

    replay = await client.post(
        f"/api/projects/{pid}/sessions/{ds['id']}/options",
        headers={"X-Idempotency-Key": "same-round"},
    )
    assert replay.status_code == 200, replay.text
    assert [o["id"] for o in replay.json()["options"]] == [
        o["id"] for o in first.json()["options"]
    ]
    assert len([c for c in prompt_spy if c["node"] == "director"]) == calls_after_first
