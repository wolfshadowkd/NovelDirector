"""字数检查：代码数出来的第 10 条硬项（`C10_length`）。

事故：一份 1200 字的章节被 Reviewer 判了 PASS。9 条清单里没有一条在数数，
`check_metrics_into_items()` 只把「全章 1200 汉字」当客观指标提示给模型参考，
而模型很容易把它读成"节奏紧凑、信息密度高"。平台按字数结算，这种假通过比写崩
更常见——写崩了作者看得见，字数不够却顶着"✅ 终审合格"。

锁五件事：

1. `length_check()` 三态（区间内 / 不足 / 超出），证据里带实际值与可接受区间。
2. **区间是「目标 ±10%」，不是平台区间**（2026-11-28）：作者要 2500 字，
   2707 字就是合格的 2500 字；2000 字才是不足。
3. `run_reviewer_v3(length_plan=...)` 在模型答完**之后**补这一条，且它不参与
   证据校验——"实际 1200 字"这句话不在正文里，进了校验就会被判成编造。
4. C10 是硬项：只有它失败也判 REWRITE，并路由到 director（篇幅不够的根因是
   beat 配额，补戏该由 Director 重排，不是让 Editor 在现有事件里硬凑字数）。
5. Editor 的提示词必须写清"当前 N 字 / 目标 M 字 / 至少还要写 X 字"，否则
   "补完戏还是 1200 字"。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services.length import accept_band, beat_plan
from app.services.quality.gate import decide, length_check, route
from app.services.reviewer_v2 import run_chapter_editor, run_reviewer_v3

#: 清单是 11 条：C10 由代码补、C11 由指标补，模型答的是剩下 9 条 +
#: C12（AI 腔）/ C13（文风可识别度）。少给两条，评审器会按「漏答 = 未通过」
#: 补上，然后因为证据是「（未回答）」整份判 REJECT——这是清单扩充后留下的陈旧夹具。
ALL_CHECKS = (
    "C1_hook",
    "C2_agency",
    "C3_event",
    "C4_mechanism",
    "C5_voice",
    "C6_repeat",
    "C7_prop",
    "C8_pov",
    "C9_leak",
    "C12_ai_smell",
    "C13_style_quality",
)

SHORT_CHAPTER = "他推开门，冷柜空着。" * 20  # ~200 字
LONG_CHAPTER = "他推开门，冷柜空着，脚步声从走廊尽头压过来。" * 95  # ~2090 字

#: 目标 2250 → 可接受 2025–2475（±10%）；平台区间 2000–2500 只作展示。
PLAN = {
    "preset": "standard",
    "target_words": 2250,
    "range_min": 2000,
    "range_max": 2500,
    "accept_min": 2025,
    "accept_max": 2475,
}


def _all_passed() -> dict:
    return {"checks": [{"check_id": cid, "passed": True, "evidence": ""} for cid in ALL_CHECKS]}


def _resp(payload: dict):
    return SimpleNamespace(parsed_json=payload, provider="omlx")


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


def test_accept_band_is_target_plus_minus_ten_percent():
    """作者说 2500 字，就是"大约 2500"——不是"2000–2500 之间随便哪个数"。"""
    assert accept_band(2500) == (2250, 2750)
    # 2707 只超目标 8%，是合格的 2500 字章节
    assert length_check(2707, target_words=2500)["passed"] is True
    # 2000 差目标 20%，该判不足（旧口径会放行）
    assert length_check(2000, target_words=2500)["passed"] is False
    # 真正的水文（超 10% 以上）照样拦
    assert length_check(2800, target_words=2500)["passed"] is False


def test_accept_band_never_dips_below_the_platform_floor():
    """平台下限是硬的：compact 档目标 2000 时不能把下限放到 1800。"""
    assert accept_band(2000, 2000) == (2000, 2200)
    # 没有目标 = 没有字数计划，不该凭空判不合格
    assert accept_band(0) == (0, 0)
    assert length_check(1200, target_words=0)["passed"] is True


def test_beat_plan_carries_both_the_platform_range_and_the_acceptance_band():
    plan = beat_plan(2000, 2500, "rich")
    assert plan["target_words"] == 2500
    assert (plan["range_min"], plan["range_max"]) == (2000, 2500)  # 平台口径
    assert (plan["accept_min"], plan["accept_max"]) == (2250, 2750)  # 验收口径


def test_length_check_passes_inside_range():
    item = length_check(2200, target_words=2250, accept_min=2025, accept_max=2475)
    assert item["check_id"] == "C10_length"
    assert item["passed"] is True
    assert item["evidence"] == ""


def test_length_check_reports_the_gap_when_short():
    item = length_check(1200, target_words=2250, accept_min=2025, accept_max=2475)
    assert item["passed"] is False
    assert "实际 1200 字" in item["evidence"]
    assert "可接受 2025–2475" in item["evidence"]
    # 修改指令必须给到"还差多少"，否则 Editor 不知道该写多长
    assert "还差约 1050 字" in item["fix"]
    assert "不许用环境描写" in item["fix"]


def test_length_check_tells_editor_to_cut_when_too_long():
    item = length_check(3200, target_words=2250, accept_min=2025, accept_max=2475)
    assert item["passed"] is False
    assert "超出上限 725 字" in item["fix"]
    assert "不要删事件" in item["fix"]


def test_length_failure_alone_is_a_rewrite_routed_to_director():
    """只有字数一条不合格也是硬伤：REWRITE，且回 Director 重排 beat 配额。

    2026-11-28 之后 C10 不再路由到 editor：Editor 的职责是删与压，
    让它在现有事件里"补够字数"只会灌水，事件数并不会变。
    """
    assert decide({"C10_length"}) == "REWRITE"
    assert route({"C10_length"}) == "director"


# ---------------------------------------------------------------------------
# Reviewer：模型答完之后由代码补一条
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_short_chapter_cannot_pass_even_if_model_says_all_yes():
    gateway = AsyncMock(return_value=_resp(_all_passed()))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_reviewer_v3(
            session=AsyncMock(), chapter_text=SHORT_CHAPTER, length_plan=PLAN
        )

    assert gateway.await_count == 1, "字数不是证据，不该触发证据补问"
    assert out.verdict == "REWRITE"
    c10 = {c.check_id: c for c in out.checks}["C10_length"]
    assert c10.passed is False
    assert "实际" in c10.evidence
    assert out.route == "director"


@pytest.mark.asyncio
async def test_long_enough_chapter_passes_the_length_check():
    gateway = AsyncMock(return_value=_resp(_all_passed()))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_reviewer_v3(
            session=AsyncMock(), chapter_text=LONG_CHAPTER, length_plan=PLAN
        )

    assert out.verdict == "PASS"
    assert {c.check_id: c.passed for c in out.checks}["C10_length"] is True


@pytest.mark.asyncio
async def test_without_a_length_plan_no_length_check_is_added():
    gateway = AsyncMock(return_value=_resp(_all_passed()))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_reviewer_v3(session=AsyncMock(), chapter_text=SHORT_CHAPTER)

    assert "C10_length" not in {c.check_id for c in out.checks}


# ---------------------------------------------------------------------------
# Editor：必须知道"还要写多少字"
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_editor_prompt_carries_the_word_gap():
    long_text = SHORT_CHAPTER + "他折回去，重新翻了一遍冷柜。" * 60
    gateway = AsyncMock(return_value=SimpleNamespace(content=long_text))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        await run_chapter_editor(
            session=AsyncMock(),
            draft_text=SHORT_CHAPTER,
            review=SimpleNamespace(rewrite_brief={}, checks=[]),
            full_repair=True,
            length_plan=PLAN,
        )

    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "字数硬要求" in prompt
    assert "当前" in prompt and "字" in prompt
    assert "至少还要写约" in prompt
    assert "不许用环境描写" in prompt


@pytest.mark.asyncio
async def test_editor_retries_once_when_full_repair_changes_nothing():
    """模型原样返回 = 作者点"一键精修"没反应。全量精修必须再试一次。"""
    gateway = AsyncMock(
        side_effect=[
            SimpleNamespace(content=SHORT_CHAPTER),
            SimpleNamespace(content=SHORT_CHAPTER + "门外传来脚步，他退了半步。" * 40),
        ]
    )
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_chapter_editor(
            session=AsyncMock(),
            draft_text=SHORT_CHAPTER,
            review=SimpleNamespace(rewrite_brief={}, checks=[]),
            full_repair=True,
        )

    assert gateway.await_count == 2
    second_prompt = gateway.await_args_list[1].kwargs["messages"][1]["content"]
    assert "上一版把原文原样返回" in second_prompt
    assert out != SHORT_CHAPTER
