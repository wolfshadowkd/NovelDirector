"""开篇三章契约：机制被锁时，提示词要**明说**，闸门失败要**反馈重试**。

真实故障（2026-11-24 21:16）：蓝图 LLM 调用成功（5152 tokens），但闸门报
「机制不可见，但蓝图仍规划了 W2」「第 1 章钩子缺少可见倒计时」，接口 422，
页面什么都不显示。用户等了 14.7 分钟，只拿到一个错误。

两个问题：

1. 系统提示词写着「若系统提示"机制被时间线禁区锁定"，则不得规划 W2」，
   但提示词从来没真的"提示"过——要模型自己把 `timeline_guards` 的
   `event_description` 与 Bible 里的道具名做字符串对齐，才推得出"机制没解锁"。
   闸门用的正是这套匹配，那就把同一个结论直接写进提示词。
2. 闸门失败直接 `raise`，把已经生成好的蓝图连同错误一起扔掉；而压力包校验
   走的是「把错误喂回去重试一次」。两者应当一致。

2026-11-25 补充：两者现在**都不再 raise**。重试用尽后走 `_degrade`——蓝图照常
交付，缺陷写进 `bp.warnings` 由页面显示。只有「章数不足」和「输出不是合法
JSON」仍然 fail-closed，因为那两种情况下交出去的东西是假的。
"""

from __future__ import annotations

import pytest

from app.schemas.arc_blueprint import (
    ArcBlueprintV3,
    ChapterBlueprint,
    CommercialGuardrails,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.services import arc_blueprint as bp_svc

WATCH_BIBLE = {
    "key_items": [{"name": "锚点手表", "item_type": "artifact", "appearance": "表盘有裂纹"}],
    "characters": [{"character_id": "c_1", "name": "林澈"}],
    "power_systems": [],
}

LOCKED_CONTRACT = {
    "timeline_guards": [
        {
            "guard_id": "tg_3",
            "event_description": "M3：林澈逃亡途中捡到锚点手表",
            "unlocked": False,
            "blocking_rule": "未解锁前禁止显形",
        }
    ]
}


def _prompt(contract, bible=WATCH_BIBLE) -> str:
    system_prompt, user_prompt = bp_svc.build_arc_blueprint_prompt(
        kernel={"story_identity": {"narrative_tone": "悬疑"}},
        bible=bible,
        genesis={"t": 0},
        contract=contract,
        architecture={},
    )
    return user_prompt


class TestMechanismLockHint:
    def test_locked_mechanism_is_stated_explicitly(self):
        text = _prompt(LOCKED_CONTRACT)
        assert "机制锁定提示" in text
        # 要写清是哪个禁区锁的，模型才知道该删掉什么
        assert "tg_3" in text
        assert "锚点手表" in text
        # 关键指令：不许规划 W2
        assert "不得**规划 W2" in text or "不得规划 W2" in text

    def test_no_hint_when_nothing_locks_the_mechanism(self):
        text = _prompt({"timeline_guards": []})
        assert "机制锁定提示" not in text

    def test_unlocked_guard_does_not_lock(self):
        unlocked = {
            "timeline_guards": [
                {
                    "guard_id": "tg_3",
                    "event_description": "M3：林澈逃亡途中捡到锚点手表",
                    "unlocked": True,
                }
            ]
        }
        assert "机制锁定提示" not in _prompt(unlocked)


class TestGateChecklist:
    """闸门判据要抄给模型，否则它只能猜「钩子里要有时间压力」算不算数。"""

    def test_checklist_spells_out_the_countdown_rule(self):
        text = _prompt(LOCKED_CONTRACT)
        assert "开篇契约自检清单" in text
        # 2026-12-12：不再硬要「具体数字 + 时间单位」，改要「可感官的紧迫时限信号」。
        # 数字写死会把下游三套策略的钩子全部绑在同一个画面上（日志 d61184d1）。
        assert "可感官的紧迫时限信号" in text
        assert "报点" in text and "灯芯将尽" in text
        assert "不要为了过关编一个具体数字" in text
        assert "危险即将爆发" in text  # 反例也要给，模型才知道这样写不行

    def test_checklist_asks_for_w1_w3_w4_and_not_w2_when_locked(self):
        text = _prompt(LOCKED_CONTRACT)
        assert "W1、W3、W4" in text
        assert "W2 也必填" not in text

    def test_checklist_asks_for_w2_when_mechanism_is_visible(self):
        text = _prompt({"timeline_guards": []})
        assert "W2 也必填" in text


def _bad_blueprint() -> ArcBlueprintV3:
    """一份过不了闸门的蓝图：第 1 章没有 W1/W3/W4 槽位，钩子也没有倒计时。"""
    return ArcBlueprintV3(
        blueprint_version="3.0",
        lifecycle_status="draft",
        target_arc_id="arc_01",
        volume_no=1,
        arc_summary="开篇危机",
        foreshadow_windows=[],
        chapters=[
            ChapterBlueprint(
                chapter_no=no,
                working_title=f"第 {no} 章",
                chapter_goal="危机直扑面门",
                entry_premise="从上一刻起手",
                active_conflict_and_pressure="威胁逼近",
                target_word_count=2500,
                estimated_turns=3,
                involved_character_ids=["c_1"],
                scene_affordances=[
SceneAffordance(affordance_id=f"wp_{no}_1", label="威胁逼近"),
SceneAffordance(affordance_id=f"wp_{no}_2", label="被迫抉择"),
],
                gravity_pull=GravityPull(advance_thread_ids=[]),
                director_freedom_space="破局手段",
                # 未过关：契约槽位一个没填，钩子也只有一句抽象威胁
                commercial_guardrails=CommercialGuardrails(
                    hook_requirement="危险即将爆发",
                ),
                exit_hook=ExitHookSpec(hook_type="cliffhanger"),
            )
            for no in (1, 2, 3)
        ],
    )


@pytest.mark.asyncio
async def test_gate_failure_is_fed_back_to_the_model_instead_of_raising(monkeypatch):
    calls: list[list[dict]] = []

    async def fake_chat_completion(**kwargs):
        calls.append(kwargs["messages"])
        return bp_svc.GatewayResponse(
            content="{}",
            parsed_json=_bad_blueprint(),
            node="onboarding",
            provider="local",
            model="m",
            latency_ms=1,
            input_tokens=1,
            output_tokens=1,
            fallback=False,
            usage_record_id=None,
        )

    monkeypatch.setattr(bp_svc.model_gateway, "chat_completion", fake_chat_completion)

    bp = await bp_svc.generate_arc_blueprint_v3(
        None,  # type: ignore[arg-type] - 测试不碰 DB
        kernel={},
        bible=WATCH_BIBLE,
        genesis={},
        contract=LOCKED_CONTRACT,
        architecture={},
        target_arc_id="arc_01",
    )

    # 第一次失败后应当带错误重试，而不是直接 422。
    # 次数是 3 而不是 2：章数不足和开篇契约是两道独立的闸，各留一次修正机会
    # （见 generate_arc_blueprint_v3 里的 max_attempts 注释）。
    assert len(calls) == 3
    retry_user_msg = calls[1][-1]["content"]
    assert "【重试】" in retry_user_msg
    assert "开篇三章契约" in retry_user_msg
    # 每次重试都要把最新的错误清单带上，不能沿用第一次的
    assert "【重试】" in calls[2][-1]["content"]

    # 所有尝试都失败后**不再 422**：三章蓝图结构是完整的，把作者等 9 分钟的
    # 成果扔掉才是真正的失败。改成降级交付，但缺陷必须写在 warnings 里，
    # 让页面能显示出来——降级可以，静默不行。
    assert len(bp.chapters) == 3
    assert bp.warnings, "降级交付必须留下 warnings，否则就是静默降级"
    assert any("开篇三章契约" in w for w in bp.warnings)
