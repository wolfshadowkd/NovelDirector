"""Reviewer v3 的证据校验与重试预算（2026-11-26 事故的回归测试）。

事故经过（`logs/llm.jsonl` + `logs/noveldirector.log`）：

    00:25:17  ea1c6f68 #1  TRUNCATED（out 32768，思考 32766）  440s
    00:32:38  ea1c6f68 #2  SUCCESS（out 2380，9 条清单全答）   62s
    00:33:40  1f0e3158 #1  整章重新审一遍

第 2 次是**有效审查**，被 `validate_evidence` 判死：C6 的证据是
`指甲缝里全是灰。……指甲缝里又嵌进了灰`，两段原文都在正文里，只因为中间用了
省略号把两处并成一条，`evidence[:30]` 整串逐字检索必然命中不了。C6 问的是
「同一动作是否重复 ≥2 次」，判 false **必须**引用两处——这条检查与"整串逐字
检索"在结构上互斥。

这里锁三件事：
1. 省略号/分号拼起来的多段引用，逐段命中即通过；任一段编造仍判死。
2. 证据写歪时只补问出错的那几条，不重跑整章。
3. 补问也救不回来时，整份重来的次数仍然有上限，最终 fail-closed。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services.reviewer_v2 import run_reviewer_v3

CHAPTER = (
    "陈屿蹲在走廊尽头的物资堆前，用指甲拨开压在最底层的罐头。"
    "他抬起手指，指甲缝里全是灰。右眼角那道浅褐色的细疤被走廊尽头的光照得淡了一些。"
    "苏晚冲出去，脚下的地面碎掉了一块，他的左脚往里陷，身体往右倾，"
    "右手抓住了墙壁，手指在混凝土上滑了一下，指甲缝里又嵌进了灰。"
)

MERGED = "指甲缝里全是灰。……指甲缝里又嵌进了灰"
FABRICATED = "指甲缝里全是灰。……他掏出一把冲锋枪"

#: 模型要答的 9 条 + C12/C13。漏答会被评审器补成「未通过 + 无证据」，
#: 于是每条都变成一次补问，用例就测不到它真正想测的东西了。
PASSING = (
    "C1_hook",
    "C2_agency",
    "C3_event",
    "C4_mechanism",
    "C5_voice",
    "C7_prop",
    "C8_pov",
    "C9_leak",
    "C12_ai_smell",
    "C13_style_quality",
)


def _review_payload(c6_evidence: str, *, c6_passed: bool = False) -> dict:
    checks = [{"check_id": cid, "passed": True, "evidence": ""} for cid in PASSING]
    checks.append({"check_id": "C6_repeat", "passed": c6_passed, "evidence": c6_evidence})
    return {"checks": checks}


def _resp(payload: dict | None):
    return SimpleNamespace(parsed_json=payload, provider="omlx")


def _gateway(*payloads):
    mock = AsyncMock(side_effect=[_resp(p) for p in payloads])
    return mock


@pytest.mark.asyncio
async def test_merged_evidence_with_ellipsis_is_accepted():
    """两处真实原文用「……」并成一条 → 通过，不补问、不重跑。"""
    gateway = _gateway(_review_payload(MERGED))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_reviewer_v3(session=AsyncMock(), chapter_text=CHAPTER)

    assert gateway.await_count == 1, "证据合法就不该再有第二次模型调用"
    assert out.verdict == "PASS"  # 只有 C6 一条软项失败
    assert {c.check_id: c.passed for c in out.checks}["C6_repeat"] is False


@pytest.mark.asyncio
async def test_fabricated_evidence_triggers_targeted_reask_not_full_rerun():
    """一条证据写歪 → 只补问那一条，整份审查保留。"""
    gateway = _gateway(
        _review_payload(FABRICATED),
        {"checks": [{"check_id": "C6_repeat", "passed": False, "evidence": "指甲缝里又嵌进了灰"}]},
    )
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_reviewer_v3(session=AsyncMock(), chapter_text=CHAPTER)

    assert gateway.await_count == 2
    first, second = gateway.await_args_list
    assert first.kwargs["task_name"].startswith("全章二值清单审查")
    assert second.kwargs["task_name"].startswith("清单审查证据补正")
    assert out.verdict == "PASS"
    assert {c.check_id: c.passed for c in out.checks}["C6_repeat"] is False


@pytest.mark.asyncio
async def test_reask_failure_falls_back_to_one_full_retry_then_fails_closed():
    """补问救不回来 → 整份重来一次；仍不成立 → fail-closed，不会无限重试。"""
    gateway = _gateway(
        _review_payload(FABRICATED),
        None,  # 补问没有返回可解析 JSON
        _review_payload(FABRICATED),
    )
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        out = await run_reviewer_v3(session=AsyncMock(), chapter_text=CHAPTER)

    assert gateway.await_count == 3
    assert out.verdict == "REJECT"
    assert all(not c.passed for c in out.checks), "fail-closed 必须全条判否"
    assert "证据不可验证" in out.checks[0].evidence
