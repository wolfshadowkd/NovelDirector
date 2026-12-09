"""流程：3B 生成开局舞台 → 确认圣经 → 直接进创作契约（跳过第 4/5 步）。

这条主线成立依赖两个后端事实，都必须有回归：

1. **确认不会新开一版**。前端的「下一步」走信封确认（`confirm_bible`），就地
   冻结当前这版；如果它像 `write_legacy_document` 那样另开一版并把九个模块记成
   `expanded`，最小骨架就会被谎报成「已扩写」，作者再也看不到补全入口。
2. **最小骨架也能编译出非空契约**。第 4/5 步不在主线上了，契约拿到的是只有
   世界 / 在场人物 / 开局地点的骨架；模型给不出规则时必须退回确定性基线，
   否则建书会被 `enforce_compiled` 打回，而作者已经等了两轮。
"""

from __future__ import annotations

import unittest.mock as mock
from typing import ClassVar

import pytest

from app.services import bible_pipeline as bp
from app.services import bible_store

from .test_architecture_v2 import _kernel, _with_opening_pack


@pytest.mark.asyncio
async def test_confirming_after_the_pack_freezes_the_same_version(
    project, session_factory
):
    """3B 之后确认：版本号不变、状态转 confirmed、模块状态保持骨架。"""
    project_id = project["project"]["id"]

    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _with_opening_pack()):
            pack = await bp.generate_opening_pack(session, project_id, ctx)
        await session.commit()
        version = pack["aggregate"].version
        modules_before = dict(pack["aggregate"].module_status)

        confirmed = await bible_store.confirm_bible(session, project_id)
        await session.commit()

        assert confirmed["version"] == version, "确认不该另开一版"
        after = await bible_store.get_working_bible(session, project_id)
        assert after.lifecycle_status == "confirmed"
        # 最小骨架不能被确认动作改写成「已扩写」：那会让第 5 步的补全入口消失。
        assert dict(after.module_status) == modules_before, (
            f"确认动作改了模块状态：{after.module_status} vs {modules_before}"
        )


@pytest.mark.asyncio
async def test_contract_compiles_from_a_minimal_skeleton(
    project, session_factory, monkeypatch
):
    """只有最小骨架时，契约必须落到确定性基线，而不是空契约。"""
    from app.services.arch_v2 import contract_constitution
    from app.services.model_gateway import model_gateway

    class _EmptyResponse:
        parsed_json: ClassVar[dict[str, object]] = {"narrative_constraints": {}}
        provider = "openai"

    async def _empty_chat(**_kwargs):
        return _EmptyResponse()

    monkeypatch.setattr(model_gateway, "chat_completion", _empty_chat)

    project_id = project["project"]["id"]
    async with session_factory() as session:
        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _with_opening_pack()):
            pack = await bp.generate_opening_pack(session, project_id, ctx)
        await session.commit()

        result = await contract_constitution.compile_contract(
            session,
            project_id,
            contract_type="baseline",
            persist=False,
            kernel=_kernel(),
            bible=pack["bible_payload"],
            genesis=pack["genesis_payload"],
        )

    rules = [
        rule
        for entries in result["contract"]["narrative_constraints"].values()
        for rule in entries
    ]
    assert rules, "最小骨架下契约不能是空的：建书会被 enforce_compiled 打回"
    assert any("确定性基线" in problem for problem in result["problems"])
