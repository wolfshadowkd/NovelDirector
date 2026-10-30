"""商业对标（第 2 步）的质量护栏。

背景：这一步曾经整块是空话 —— 节奏指导写着「前三章节奏安排与核心冲突爆发节奏建议」，
爽点周期写着「爽点兑现周期建议（例如：…）」，三条避坑是「避坑预警1/2/3」，
创新可行度恒为 85 分。原因是 prompt 骨架里写的是**字段说明**而不是占位符，
模型把它们当正文逐字照抄，而校验只判 `"pace_advice" in data`。
与 ADR-020 修世界观时是同一类错误（ADR-023 记录了结论）。
"""

from __future__ import annotations

import pytest

from app.services import onboarding as ob

#: 曾经被模型逐字照抄的那份骨架（日志 15:12:25 的原始输出）。
ECHOED_PAYLOAD = {
    "benchmark_title": "诡秘之主",
    "pace_advice": "前三章节奏安排与核心冲突爆发节奏建议",
    "payoff_cycle": "爽点兑现周期建议（例如：小爽点每章1个，大高潮每3-5章爆发一次）",
    "toxic_warnings": ["避坑预警1（读者最讨厌的毒点）", "避坑预警2", "避坑预警3"],
    "innovation_score": 85,
    "suggestions": ["商业化提升建议1", "商业化提升建议2"],
}

CLEAN_PAYLOAD = {
    "benchmark_title": "宿命之环",
    "pace_advice": (
        "第1章：林寻在逃亡中被好友推开、亲眼看着他被感染者撕碎，章末手表指针逆跳；"
        "第2章：他回到三小时前，带着记忆试错，用一次小胜证明记忆是唯一筹码，却发现每次回溯都在丢失片段；"
        "第3章：他主动设计第三次循环，用信息差拿下第一个实质进展，章末手表刻度只剩七格。"
    ),
    "payoff_cycle": "小爽点每 2 章一次（用先知信息躲过必死局），大高潮每 6 章一次（改写一次既定死亡）。",
    "toxic_warnings": [
        "回溯若没有代价，林寻的每次失败都不痛，读者会失去紧张感，必须让他丢失记忆片段。",
        "同一段逃亡重复叙述三次会劝退，每次循环必须带来新线索或新视角。",
        "手表次数若不设上限，冲突会归零，必须让刻度可见且会耗尽。",
    ],
    "innovation_score": 82,
    "suggestions": [
        "第 2 章末尾让手表刻度第一次减少，把代价可视化。",
        "第 3 章让好友察觉主角「知道太多」，制造关系张力。",
    ],
}


def test_prompt_contains_no_example_prose() -> None:
    """骨架里不能再出现可被当成正文的字段说明。"""
    prompt = ob._market_fit_prompt(
        idea_summary="末世中好友牺牲，主角捡到能回溯的手表",
        genre_primary="time_loop",
        platform_id="qidian",
        bench_title="宿命之环",
        bench_why="循环开局范本",
        match="platform_other_genre",
    )
    for marker in ob._MARKET_ECHO_MARKERS:
        assert marker not in prompt, f"骨架里仍有示例值：{marker}"
    assert "85" not in prompt, "分数不能写死在骨架里"
    # 占位符必须明显是占位符，且提示里明确禁止照抄
    assert "<" in prompt and "禁止照抄" in prompt


def test_prompt_forbids_borrowing_settings_when_genre_differs() -> None:
    common = {
        "idea_summary": "末世中好友牺牲，主角捡到能回溯的手表",
        "genre_primary": "time_loop",
        "platform_id": "qidian",
        "bench_title": "宿命之环",
        "bench_why": "循环开局范本",
    }
    near = ob._market_fit_prompt(match="platform_other_genre", **common)
    exact = ob._market_fit_prompt(match="exact", **common)
    assert "严禁套用它的设定" in near
    assert "严禁套用它的设定" not in exact


def test_echoed_output_is_rejected() -> None:
    problems = ob._market_fit_problems(ECHOED_PAYLOAD, genre_primary="time_loop")
    assert problems, "照抄骨架的输出必须被判脏"
    assert any("骨架示例值" in p for p in problems)
    assert any("pace_advice 太短" in p for p in problems)


def test_clean_output_passes() -> None:
    assert ob._market_fit_problems(CLEAN_PAYLOAD, genre_primary="time_loop") == []


def test_payoff_without_numbers_is_rejected() -> None:
    payload = dict(CLEAN_PAYLOAD, payoff_cycle="小爽点要经常给，大高潮要够猛")
    problems = ob._market_fit_problems(payload, genre_primary="time_loop")
    assert any("章距数字" in p for p in problems)


def test_duplicate_warnings_are_rejected() -> None:
    payload = dict(
        CLEAN_PAYLOAD,
        toxic_warnings=[CLEAN_PAYLOAD["toxic_warnings"][0]] * 3,
    )
    problems = ob._market_fit_problems(payload, genre_primary="time_loop")
    assert any("重复" in p for p in problems)


@pytest.mark.asyncio
async def test_benchmark_prefers_platform_neighbour_with_signal(session_factory) -> None:
    """末世/时间循环 + 起点 不该再被对标到《诡秘之主》。

    起点没有 time_loop 种子，退到「同平台近题材」时有三本 suspense，
    必须按信号词挑出真正讲「循环」的那本（宿命之环），而不是按插入顺序取第一本。
    """
    async with session_factory() as session:
        await ob.ensure_benchmarks_seeded(session)
        row, match = await ob._pick_benchmark(
            session, platform_id="qidian", genre_primary="time_loop", benchmark_work_id=None
        )
    assert row is not None
    assert match == "platform_other_genre"
    assert row["title"] == "宿命之环", f"挑到了 {row['title']}"
    assert row["title"] != "诡秘之主"


@pytest.mark.asyncio
async def test_benchmark_exact_match_wins(session_factory) -> None:
    async with session_factory() as session:
        await ob.ensure_benchmarks_seeded(session)
        row, match = await ob._pick_benchmark(
            session, platform_id="fanqie", genre_primary="time_loop", benchmark_work_id=None
        )
    assert row is not None
    assert match == "exact"
    assert row["title"] == "十日终焉"


@pytest.mark.asyncio
async def test_benchmark_selection_is_deterministic(session_factory) -> None:
    async with session_factory() as session:
        await ob.ensure_benchmarks_seeded(session)
        picks = [
            (await ob._pick_benchmark(
                session, platform_id="qidian", genre_primary="apocalypse", benchmark_work_id=None
            ))[0]["title"]
            for _ in range(3)
        ]
    assert len(set(picks)) == 1, f"同一输入选出了不同标杆：{picks}"


@pytest.mark.asyncio
async def test_degraded_fallback_is_genre_specific(session_factory) -> None:
    """模型给不出结果时，兜底必须按题材分开，且明确标记 degraded、不打分。"""
    async with session_factory() as session:
        await ob.ensure_benchmarks_seeded(session)
        loop = await ob.evaluate_market_fit(session, "末世回溯救好友", "time_loop", "qidian")
        apoc = await ob.evaluate_market_fit(session, "末世回溯救好友", "apocalypse", "qidian")

    assert loop.degraded is True
    assert loop.innovation_score is None, "没有模型判断就不该给分数"
    assert loop.pace_advice != apoc.pace_advice, "兜底不能是所有题材共用一份模板"
    assert len(loop.toxic_warnings) == 3
    assert len(loop.suggestions) == 2
    assert loop.benchmark_match in {
        "author",
        "exact",
        "genre_cross_platform",
        "platform_other_genre",
        "any",
    }
