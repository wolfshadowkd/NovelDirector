"""质量闸门（v4.0 P0-4）与冷读者（P0-5）的验收测试。

对应方案 §7.5 / §8.6：
- 人为让 Reviewer 返回空 → 必须 REJECT，不得 finalize
- 人为让 Reviewer 编造证据 → 必须重跑，重跑仍编造则 REJECT
- 两轮不过 → needs_human（由调用方处理），不得静默定稿
- 本次日志的终稿跑 ColdReader 必须 REJECT（它是已知的失败样本）
"""

from __future__ import annotations

import pytest

from app.services.cold_reader import ColdReaderOutput, cold_verdict
from app.services.quality.gate import ROUTE, decide, route, validate_evidence
from app.schemas.execution_v3 import CheckItem


def test_decide_pass_when_nothing_failed():
    assert decide(set()) == "PASS"


def test_decide_rejects_when_no_hook_or_no_event():
    """没有钩子或没有事件，不是改稿能救的。"""
    assert decide({"C1_hook"}) == "REJECT"
    assert decide({"C3_event"}) == "REJECT"


def test_decide_rewrites_on_other_hard_failures():
    assert decide({"C2_agency"}) == "REWRITE"
    assert decide({"C4_mechanism"}) == "REWRITE"


def test_decide_passes_single_soft_failure():
    """单条软项失败不值得整章重跑。"""
    assert decide({"C6_repeat"}) == "PASS"
    assert decide({"C6_repeat", "C5_voice"}) == "REWRITE"


def test_route_takes_the_most_upstream_level():
    """病灶分布在多层时，取最上游——Editor 改不动蓝图的事。"""
    assert route({"C3_event", "C6_repeat"}) == "blueprint"
    assert route({"C2_agency", "C6_repeat"}) == "director"
    assert route({"C6_repeat"}) == "editor"
    assert route(set()) == "editor"


def test_every_check_has_a_route():
    from app.services.quality.gate import CHECKLIST

    for item in CHECKLIST:
        assert item["check_id"] in ROUTE, f"{item['check_id']} 没有路由，失败后无人认领"


def test_validate_evidence_rejects_fabricated_quotes():
    text = "林澈摸到冷柜前，铁皮割开虎口。"
    ok = [CheckItem(check_id="C3_event", passed=False, evidence="铁皮割开虎口")]
    assert validate_evidence(ok, text) == []

    fabricated = [CheckItem(check_id="C3_event", passed=False, evidence="他掏出一把冲锋枪")]
    assert validate_evidence(fabricated, text), "编造的原文必须被判无效"

    missing = [CheckItem(check_id="C3_event", passed=False, evidence="")]
    assert validate_evidence(missing, text), "未通过的项必须给证据"


def test_validate_evidence_accepts_merged_quote_with_ellipsis():
    """C6 判"重复"必须引用两处原文，模型只能用「……」并成一条——不能因此判死。

    2026-11-26 的日志：一份 440s+62s 的有效审查就是因为这个整章重跑了一遍。
    """
    text = "他抬起手指，指甲缝里全是灰。手指在混凝土上滑了一下，指甲缝里又嵌进了灰。"
    merged = [
        CheckItem(
            check_id="C6_repeat",
            passed=False,
            evidence="指甲缝里全是灰。……指甲缝里又嵌进了灰",
        )
    ]
    assert validate_evidence(merged, text) == []


def test_validate_evidence_rejects_when_any_fragment_is_fabricated():
    """拆段之后仍然逐段检索：有一段编造，整条照样判死。"""
    text = "他抬起手指，指甲缝里全是灰。"
    half_fake = [
        CheckItem(
            check_id="C6_repeat",
            passed=False,
            evidence="指甲缝里全是灰。……他掏出一把冲锋枪",
        )
    ]
    bad = validate_evidence(half_fake, text)
    assert bad, "并成一条不代表可以夹带编造的原文"
    assert "冲锋枪" in bad[0]


def test_validate_evidence_ignores_quote_style_and_spaces():
    """模型把正文的「“”」换成 `"`、或在标点间塞空格，不该让真证据判死。"""
    text = "“进去。”她说。语气柔软，但没有退让。"
    sloppy = [CheckItem(check_id="C5_voice", passed=False, evidence='" 进去。 " 她说')]
    assert validate_evidence(sloppy, text) == []


def test_evidence_failures_carries_the_original_quote():
    """补问提示词要把模型自己写的片段回显给它，所以细节版必须带 evidence。"""
    from app.services.quality.gate import evidence_failures

    text = "林澈摸到冷柜前，铁皮割开虎口。"
    checks = [CheckItem(check_id="C3_event", passed=False, evidence="他掏出一把冲锋枪")]
    failures = evidence_failures(checks, text)
    assert len(failures) == 1
    assert failures[0]["check_id"] == "C3_event"
    assert failures[0]["evidence"] == "他掏出一把冲锋枪"
    assert "C3_event" in failures[0]["message"]


def test_cold_reader_rejects_known_bad_chapter():
    """日志终稿的读者反应：读不出事件、读不出冲突、不想点下一章。"""
    output = ColdReaderOutput(
        continue_after_300=2,
        one_line_summary="说不出来",
        protagonist_want="不知道",
        opposition="不知道",
        binge_intent=1,
        why="一直在摸黑找东西，没看出要找什么",
    )
    assert cold_verdict(output) == "REJECT"


def test_cold_reader_rejects_when_reader_cannot_name_the_conflict():
    output = ColdReaderOutput(
        continue_after_300=4,
        one_line_summary="主角在避难所里找罐头",
        protagonist_want="找吃的",
        opposition="不知道",
        binge_intent=4,
    )
    assert cold_verdict(output) == "REJECT", "读不出谁在阻止 = 没有冲突"


def test_cold_reader_rewrites_on_ai_smell_or_slow_start():
    output = ColdReaderOutput(
        continue_after_300=5,
        one_line_summary="主角在避难所里找罐头",
        protagonist_want="找吃的",
        opposition="断电倒计时",
        binge_intent=5,
        ai_smell_quotes=["目光如刀", "冷硬如铁", "死死压回眼底"],
    )
    assert cold_verdict(output) == "REWRITE"

    slow = output.model_copy(update={"ai_smell_quotes": [], "continue_after_300": 3})
    assert cold_verdict(slow) == "REWRITE"


def test_cold_reader_passes_a_real_hook():
    output = ColdReaderOutput(
        continue_after_300=5,
        one_line_summary="林澈用最后一次回溯换掉了顾言的死法",
        protagonist_want="救回顾言",
        opposition="断电倒计时和刀疤的人",
        binge_intent=5,
    )
    assert cold_verdict(output) == "PASS"


@pytest.mark.asyncio
async def test_cold_reader_fails_closed_without_model():
    """没有真实读者反馈时不能判 PASS——没被读过的章节不该当作可发布。"""
    from unittest.mock import AsyncMock, patch

    from app.services.cold_reader import run_cold_reader

    empty = AsyncMock()
    empty.provider = "omlx"
    empty.parsed_json = None

    with patch(
        "app.services.model_gateway.model_gateway.chat_completion", return_value=empty
    ):
        out = await run_cold_reader(session=AsyncMock(), chapter_text="一段正文。")

    assert out.verdict == "REJECT"
