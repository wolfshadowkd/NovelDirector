"""FR-DIR-13 在规划阶段生效：作者意图必须进 Planner 提示词。

导演台的选项/预览注入意图只能救「已经开写」的章节；如果细纲阶段按通用套路
出牌（每章一个打脸爽点），等到导演台再纠正已经来不及了。
"""

import pytest

from app.services import onboarding
from app.services.model_gateway import GatewayResponse

WORLD_BIBLE = {
    "power_system": {"name": "解析之眼", "description": "拆解万物词条"},
    "hidden_truth": "钟楼其实是时间锚点",
}
CHARACTERS = [
    {"name": "林昭", "role": "protagonist", "core_desire": "找回妹妹"},
]


class _Gateway:
    """捕获提示词后返回「没有模型」，让调用方走 fake 模板大纲。

    这些用例只关心提示词里有没有作者意图，不关心大纲内容，所以用一个
    `provider="fake"` 的空响应：那是「根本没有模型」的语义，模板路径仍然成立。
    """

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def chat_completion(self, **kwargs):
        self.prompts.append(kwargs["messages"][-1]["content"])
        return GatewayResponse(
            content="",
            parsed_json=None,
            node="onboarding",
            provider="fake",
            model="stub",
            latency_ms=1,
        )


async def _generate_plan(client, project_id: str | None, preset: str = "standard"):
    return await client.post(
        "/api/onboarding/generate-plan",
        json={
            "title": "雾港试作",
            "genre_primary": "suspense",
            "platform_id": "fanqie",
            "world_bible": WORLD_BIBLE,
            "characters": CHARACTERS,
            "length_preset": preset,
            "project_id": project_id,
        },
    )


@pytest.mark.asyncio
async def test_planner_prompt_carries_author_intent(client, project, monkeypatch):
    pid = project["project"]["id"]
    saved = await client.patch(
        f"/api/projects/{pid}/intent",
        json={
            "author_intent": "全书写成慢热悬疑，不靠打脸爽点推进",
            "current_focus": "第一卷只推钟楼线，别开新支线",
        },
    )
    assert saved.status_code == 200, saved.text

    gateway = _Gateway()
    monkeypatch.setattr(onboarding, "model_gateway", gateway)

    response = await _generate_plan(client, pid)
    assert response.status_code == 200, response.text
    assert gateway.prompts, "规划必须真的调用模型"
    prompt = gateway.prompts[-1]
    assert "作者意图" in prompt
    assert "慢热悬疑" in prompt
    assert "第一卷只推钟楼线" in prompt
    # 意图块必须在题材/篇幅约束之前——先服从作者，再谈套路与硬约束。
    assert prompt.index("作者意图") < prompt.index("篇幅约束")


@pytest.mark.asyncio
async def test_planner_without_project_has_no_intent_block(client, monkeypatch):
    gateway = _Gateway()
    monkeypatch.setattr(onboarding, "model_gateway", gateway)

    response = await _generate_plan(client, None)
    assert response.status_code == 200, response.text
    assert "作者意图" not in gateway.prompts[-1]


@pytest.mark.asyncio
async def test_planner_prompt_follows_length_preset(client, project, monkeypatch):
    """档位 -> Beat 数必须写进提示词，且与校审硬校验读同一份计划。"""
    pid = project["project"]["id"]
    gateway = _Gateway()
    monkeypatch.setattr(onboarding, "model_gateway", gateway)

    compact = await _generate_plan(client, pid, preset="compact")
    rich = await _generate_plan(client, pid, preset="rich")
    assert compact.status_code == 200 and rich.status_code == 200

    compact_prompt, rich_prompt = gateway.prompts[-2], gateway.prompts[-1]
    assert "每章必须恰好" in compact_prompt and "每章必须恰好" in rich_prompt
    # 番茄 2000-2500：精简取下限、丰满取上限，Beat 数随之不同。
    assert "每章目标 2000 字" in compact_prompt
    assert "每章目标 2500 字" in rich_prompt
