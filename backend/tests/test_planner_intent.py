"""作者意图必须真的进到「排章」的提示词里。

导演台的选项/预览注入意图只能救「已经开写」的章节；如果排章阶段按通用套路
出牌（每章一个打脸爽阶），等到导演台再纠正已经来不及了。

建书期不再单独生成章节局面卡，所以这条约束现在落在两个地方：
* `_intent_block()`：排章提示词拼装时用；
* `build_arc_blueprint_prompt()`：导演台/结算续排时的局面卡提示词。
这里钉住前者，后者见 `test_arc_blueprint.py`。
"""

import pytest

from app.services import onboarding


def test_intent_block_carries_author_intent_before_constraints():
    """意图块必须在题材/篇幅约束之前——先服从作者，再谈套路与硬约束。"""
    block = onboarding._intent_block(
        {
            "author_intent": "全书写成慢热悬疑，不靠打脸爽点推进",
            "current_focus": "第一卷只推钟楼线，别开新支线",
        }
    )
    assert "作者意图" in block
    assert "慢热悬疑" in block
    assert "第一卷只推钟楼线" in block


def test_intent_block_is_empty_without_intent():
    assert onboarding._intent_block({}) == ""
    assert onboarding._intent_block({"author_intent": "", "current_focus": ""}) == ""


@pytest.mark.asyncio
async def test_project_intent_reads_the_project_columns(monkeypatch):
    """意图存在项目上，不在草稿里：按项目读，而不是靠前端传。"""
    from unittest.mock import AsyncMock

    async def fake_fetch_one(session, sql, **params):
        return {"author_intent": " 慢热 ", "current_focus": "钟楼线"}

    monkeypatch.setattr(onboarding, "fetch_one", fake_fetch_one)

    intent = await onboarding._project_intent(AsyncMock(), "p1")
    assert intent == {"author_intent": "慢热", "current_focus": "钟楼线"}
    # 草稿项目（还没有 project_id）不注入意图
    assert await onboarding._project_intent(AsyncMock(), None) == {
        "author_intent": "",
        "current_focus": "",
    }
