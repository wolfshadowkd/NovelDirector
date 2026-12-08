"""定点编辑：解析 → 定位 → 回贴。

这组测试锁的是**"病灶外零改动"**这个结构性保证，而不是模型表现：

- `apply_edits` 只替换锚点覆盖的字节，其余文字必须逐字节相同；
- 锚点在正文里找不到时，**丢弃这一条**，绝不退化成"整段重写"；
- 同一句话出现多次时按 `occurrence` 定位，不猜。

日志背景：全文重写三轮里六到七成改动落在病灶之外（删氛围句、顺手润色），
两次把字数压到平台下限以下。定点编辑的收益就是把"不该改"从概率问题变成
结构问题。
"""

from __future__ import annotations

import pytest

from app.services.quality.edits import (
    Edit,
    apply_edits,
    find_all,
    off_target_changes,
    parse_edits,
)

TEXT = (
    "沈一舟贴着墙根蹲下，背包压在后腰。\n"
    "他听见远处有滴水声，断断续续。\n"
    "苏晚的膝盖微微一软，他伸手扶住她。\n"
    "格栅没有亮，冷光只剩门框边缘一条线。\n"
    "苏晚的膝盖微微一软，这次她自己稳住了。\n"
    "危机落幕了，但他知道，它还会再来。"
)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


def test_parses_the_documented_shape():
    edits, errors = parse_edits(
        {
            "edits": [
                {
                    "check_id": "C6_repeat",
                    "op": "delete",
                    "anchor": "苏晚的膝盖微微一软",
                    "occurrence": "all_but_first",
                    "reason": "重复动作只留一次",
                }
            ]
        }
    )
    assert errors == []
    assert len(edits) == 1
    assert edits[0].op == "delete"
    assert edits[0].occurrence == "all_but_first"


def test_accepts_a_bare_list_and_alias_keys():
    """弱模型经常写成 rewrite / new / quote——认近义词，但不猜动作。"""
    edits, errors = parse_edits(
        [
            {
                "check": "C5_voice",
                "action": "rewrite",
                "quote": "背包压在后腰",
                "new": "背包坠在后腰",
            }
        ]
    )
    assert errors == []
    assert edits[0].op == "replace"
    assert edits[0].anchor == "背包压在后腰"
    assert edits[0].text == "背包坠在后腰"
    assert edits[0].check_id == "C5_voice"


def test_rejects_unknown_op_and_missing_pieces():
    edits, errors = parse_edits(
        {
            "edits": [
                {"check_id": "C1", "op": "polish", "anchor": "冷光"},
                {"check_id": "C1", "op": "replace", "anchor": "", "text": "x"},
                {"check_id": "C1", "op": "replace", "anchor": "冷光", "text": ""},
                {"check_id": "C1", "op": "delete", "anchor": "冷光"},
            ]
        }
    )
    assert len(edits) == 1, "只有最后一条是合法的"
    assert len(errors) == 3


def test_reports_garbage_payload():
    edits, errors = parse_edits("这不是 JSON")
    assert edits == []
    assert errors


# ---------------------------------------------------------------------------
# 定位
# ---------------------------------------------------------------------------


def test_find_all_returns_every_occurrence():
    assert len(find_all(TEXT, "膝盖微微一软")) == 2


def test_find_all_falls_back_to_whitespace_insensitive_match():
    """模型抄锚点时常把跨段落的换行吃掉，这种差异不该让整条编辑作废。"""
    assert find_all(TEXT, "断断续续。\n苏晚的膝盖") != []
    assert find_all(TEXT, "断断续续。苏晚的膝盖") != []


# ---------------------------------------------------------------------------
# 回贴
# ---------------------------------------------------------------------------


def test_replace_touches_only_the_anchor():
    result = apply_edits(
        TEXT,
        [Edit(check_id="C5_voice", op="replace", anchor="背包压在后腰", text="背包坠在后腰")],
    )
    assert result.changed
    assert result.text == TEXT.replace("背包压在后腰", "背包坠在后腰")
    # 除锚点外逐字节相同
    assert result.text.replace("背包坠在后腰", "背包压在后腰") == TEXT


def test_insert_after_keeps_the_anchor_untouched():
    result = apply_edits(
        TEXT,
        [
            Edit(
                check_id="C1_hook",
                op="insert_after",
                anchor="危机落幕了，但他知道，它还会再来。",
                text="40分钟后，格栅将熄灭。",
            )
        ],
    )
    assert result.text == TEXT + "40分钟后，格栅将熄灭。"
    assert result.text.startswith(TEXT)


def test_insert_before_keeps_the_anchor_untouched():
    result = apply_edits(
        TEXT,
        [Edit(check_id="C4", op="insert_before", anchor="格栅没有亮", text="表壳冰凉刺骨。")],
    )
    assert "表壳冰凉刺骨。格栅没有亮" in result.text
    assert len(result.text) == len(TEXT) + len("表壳冰凉刺骨。")


def test_delete_with_all_but_first_keeps_the_first_occurrence():
    """C6 是集合操作：保留一处、删其余，不是"替换某一句"。"""
    result = apply_edits(
        TEXT,
        [
            Edit(
                check_id="C6_repeat",
                op="delete",
                anchor="苏晚的膝盖微微一软，这次她自己稳住了。",
                occurrence="first",
            )
        ],
    )
    assert result.text.count("膝盖微微一软") == 1
    assert "这次她自己稳住了" not in result.text


def test_delete_refuses_to_leave_a_dangling_fragment():
    """删掉半句会留下「，这次她自己稳住了。」——这种编辑必须被拦下。"""
    result = apply_edits(
        TEXT,
        [Edit(check_id="C6_repeat", op="delete", anchor="苏晚的膝盖微微一软", occurrence="2")],
    )
    assert not result.changed
    assert result.text == TEXT
    assert "残句" in result.skipped[0]["skip_reason"]


def test_occurrence_picks_the_right_instance():
    first = apply_edits(
        TEXT, [Edit(check_id="C", op="replace", anchor="苏晚的膝盖微微一软", text="A", occurrence="first")]
    )
    second = apply_edits(
        TEXT, [Edit(check_id="C", op="replace", anchor="苏晚的膝盖微微一软", text="B", occurrence="2")]
    )
    assert "A，他伸手扶住她" in first.text
    assert "B，这次她自己稳住了" in second.text


def test_out_of_range_occurrence_is_skipped_not_guessed():
    result = apply_edits(
        TEXT, [Edit(check_id="C", op="replace", anchor="苏晚的膝盖微微一软", text="X", occurrence="3")]
    )
    assert not result.changed
    assert result.text == TEXT
    assert "第 3 次" in result.skipped[0]["skip_reason"]


def test_missing_anchor_is_skipped_not_rewritten():
    """锚点对不上时丢弃这条编辑——宁可少修一处，也不碰不该碰的地方。"""
    result = apply_edits(
        TEXT, [Edit(check_id="C1", op="replace", anchor="这句话正文里没有", text="新文字")]
    )
    assert not result.changed
    assert result.text == TEXT
    assert "找不到" in result.skipped[0]["skip_reason"]


def test_overlapping_edits_keep_the_first_and_drop_the_rest():
    result = apply_edits(
        TEXT,
        [
            Edit(check_id="A", op="replace", anchor="格栅没有亮，冷光只剩门框边缘一条线。", text="换掉整句。"),
            Edit(check_id="B", op="replace", anchor="冷光只剩门框边缘", text="改中间。"),
        ],
    )
    assert result.text.count("换掉整句。") == 1
    assert "改中间" not in result.text
    assert any("重叠" in s["skip_reason"] for s in result.skipped)


def test_multiple_edits_apply_without_shifting_each_other():
    """前面的编辑不能把后面锚点的位置搞乱（从后往前写回）。"""
    result = apply_edits(
        TEXT,
        [
            Edit(check_id="A", op="replace", anchor="沈一舟贴着墙根蹲下", text="沈一舟靠着墙根蹲下"),
            Edit(check_id="B", op="replace", anchor="危机落幕了", text="危机暂时落幕了"),
        ],
    )
    assert "沈一舟靠着墙根蹲下" in result.text
    assert result.text.endswith("危机暂时落幕了，但他知道，它还会再来。")


def test_empty_edit_list_changes_nothing():
    result = apply_edits(TEXT, [])
    assert result.text == TEXT
    assert not result.changed
    assert result.summary() == "没有可用的编辑"


# ---------------------------------------------------------------------------
# 全文重写兜底时的病灶外改动审计
# ---------------------------------------------------------------------------


def test_off_target_flags_sentences_no_check_points_at():
    before = "甲走进房间。乙在看表。丙把灯关了。"
    after = "甲走进房间。乙盯着秒针。灯灭了。"
    off = off_target_changes(before, after, ["丙把灯关了"])
    assert "乙在看表。" in off
    assert "丙把灯关了。" not in off


def test_off_target_is_empty_when_nothing_changed():
    assert off_target_changes(TEXT, TEXT, ["任意证据"]) == []


# ---------------------------------------------------------------------------
# Editor：提示词只要求"提交编辑"，不要求"输出全文"
# ---------------------------------------------------------------------------


def _review_with_evidence():
    from app.schemas.execution_v3 import ChapterReviewOutputV3, CheckItem

    checks = [
        CheckItem(check_id="C6_repeat", question="重复?", passed=False,
                  evidence="苏晚的膝盖微微一软", fix="删掉重复的那一处"),
        CheckItem(check_id="C1_hook", question="钩子?", passed=False,
                  evidence="危机落幕了，但他知道，它还会再来。", fix="章末给出倒计时"),
        CheckItem(check_id="C2_agency", question="主动性?", passed=True),
    ]
    return ChapterReviewOutputV3(
        verdict="REWRITE",
        checks=checks,
        rewrite_brief={"must_add": ["章末给出倒计时"], "must_change": [], "must_cut": []},
        route="editor",
    )


@pytest.mark.asyncio
async def test_editor_edits_applies_the_list_and_returns_a_report():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.reviewer_v2 import run_chapter_editor_edits

    gateway = AsyncMock(
        return_value=SimpleNamespace(
            content="",
            parsed_json={
                "edits": [
                    {
                        "check_id": "C1_hook",
                        "op": "insert_after",
                        "anchor": "危机落幕了，但他知道，它还会再来。",
                        "text": "40分钟后，格栅将熄灭。",
                    }
                ]
            },
        )
    )
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        text, report = await run_chapter_editor_edits(
            session=AsyncMock(), draft_text=TEXT, review=_review_with_evidence()
        )

    assert text == TEXT + "40分钟后，格栅将熄灭。"
    assert report["mode"] == "edits"
    assert len(report["edits"]) == 1
    assert report["applied_checks"] == ["C1_hook"]
    # 只多出插入的那一段，其余逐字节相同
    assert text.startswith(TEXT)


@pytest.mark.asyncio
async def test_editor_edits_prompt_asks_for_json_and_shows_where_evidence_is():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.reviewer_v2 import run_chapter_editor_edits

    gateway = AsyncMock(return_value=SimpleNamespace(content="", parsed_json={"edits": []}))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        await run_chapter_editor_edits(
            session=AsyncMock(), draft_text=TEXT, review=_review_with_evidence()
        )

    prompt = gateway.await_args_list[0].kwargs["messages"][1]["content"]
    assert "不许重写整章" in prompt
    assert "证据原文" in prompt
    # 同一句证据出现两次时，必须告诉模型是哪两处，否则它会自己挑一处改
    assert "出现 2 次" in prompt
    assert "occurrence" in gateway.await_args_list[0].kwargs["messages"][0]["content"]


@pytest.mark.asyncio
async def test_editor_edits_retries_once_when_the_model_answers_in_prose():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.reviewer_v2 import run_chapter_editor_edits

    gateway = AsyncMock(
        side_effect=[
            SimpleNamespace(content="好，我把这一段改了。", parsed_json=None),
            SimpleNamespace(
                content="",
                parsed_json={
                    "edits": [
                        {"check_id": "C6_repeat", "op": "delete",
                         "anchor": "苏晚的膝盖微微一软，这次她自己稳住了。"}
                    ]
                },
            ),
        ]
    )
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        text, report = await run_chapter_editor_edits(
            session=AsyncMock(), draft_text=TEXT, review=_review_with_evidence()
        )

    assert gateway.await_count == 2
    assert report["edits"]
    assert "这次她自己稳住了" not in text


@pytest.mark.asyncio
async def test_editor_edits_returns_the_draft_untouched_when_it_cannot_parse():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.reviewer_v2 import run_chapter_editor_edits

    gateway = AsyncMock(return_value=SimpleNamespace(content="这不是 JSON", parsed_json=None))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        text, report = await run_chapter_editor_edits(
            session=AsyncMock(), draft_text=TEXT, review=_review_with_evidence()
        )

    assert text == TEXT
    assert report["edits"] == []
    assert report["errors"]


def test_replace_wins_over_delete_on_the_same_sentence():
    """同一条句子上"删整句"和"改写整句"打架时，保改写。

    丢一条删除只是留下冗余（复检会再报 C6）；丢一条改写则是把病灶原样留着。
    """
    sentence = "银色表壳冰凉跳动首次显形，但他没有把它当成可以解释的事。"
    text = TEXT.replace("格栅没有亮，冷光只剩门框边缘一条线。", sentence)
    result = apply_edits(
        text,
        [
            Edit(check_id="C6_repeat", op="delete", anchor=sentence),
            Edit(check_id="C4_mechanism", op="replace", anchor=sentence, text="表壳冰得他指尖发麻，呼吸乱了半拍。"),
        ],
    )
    assert "表壳冰得他指尖发麻，呼吸乱了半拍。" in result.text
    assert sentence not in result.text
    assert any("重叠" in s["skip_reason"] for s in result.skipped)
    assert [e["check_id"] for e in result.applied] == ["C4_mechanism"]


def test_insert_after_refuses_to_cut_a_sentence_in_half():
    """锚点收在半句中间时，插入会把句子截断（"显形他的手指僵了半秒。，"）。"""
    result = apply_edits(
        TEXT,
        [
            Edit(
                check_id="C4_mechanism",
                op="insert_after",
                anchor="苏晚的膝盖微微一软",
                text="他的手指僵了半秒。",
            )
        ],
    )
    assert not result.changed
    assert "句末" in result.skipped[0]["skip_reason"]


def test_insert_before_refuses_to_cut_the_previous_sentence():
    result = apply_edits(
        TEXT,
        [Edit(check_id="C4", op="insert_before", anchor="冷光只剩门框边缘", text="表壳冰凉刺骨。")],
    )
    assert not result.changed
    assert "句子开头" in result.skipped[0]["skip_reason"]


# ---------------------------------------------------------------------------
# 字数与「补事件」的冲突
# ---------------------------------------------------------------------------


def test_split_by_length_groups_edits_by_whether_they_change_the_word_count():
    """护栏要摘的是「把字数推向错误方向」的那几条，所以得先分得出来。"""
    from app.services.quality.edits import split_by_length

    longer = Edit(check_id="C1_event", op="insert_after", anchor="甲。", text="很长的一段新事件。")
    shorter = Edit(check_id="C6_repeat", op="delete", anchor="重复的一整句话。")
    same = Edit(check_id="C8_pov", op="replace", anchor="三百年来第一次。", text="他第一次听说了。")
    grown = Edit(check_id="C6_repeat", op="replace", anchor="短句。", text="换成一句明显更长的话。")

    got_longer, got_shorter, got_same = split_by_length([longer, shorter, same, grown])
    assert got_longer == [longer, grown]
    assert got_shorter == [shorter]
    assert got_same == [same]


def _plan_over_the_ceiling() -> dict:
    return {"target_words": 2500, "accept_min": 2250, "accept_max": 2750}


@pytest.mark.asyncio
async def test_editor_forbids_new_events_when_the_chapter_is_over_the_ceiling():
    """超上限时，「必须补上这些事件」和「必须删到区间内」是互相打架的两条指令。

    回归（2026-12-08 01:38 / 01:41）：编辑照着补事件，稿子从 2761 涨到 2956，
    随后被护栏整轮丢掉——连同它同时修对的 C6_repeat 一起丢。
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.reviewer_v2 import run_chapter_editor_edits

    long_text = TEXT * 80  # 远超 2750 字上限
    gateway = AsyncMock(return_value=SimpleNamespace(content="", parsed_json={"edits": []}))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        await run_chapter_editor_edits(
            session=AsyncMock(),
            draft_text=long_text,
            review=_review_with_evidence(),
            length_plan=_plan_over_the_ceiling(),
        )

    prompt = gateway.await_args_list[0].kwargs["messages"][1]["content"]
    assert "一条事件都不要新增" in prompt
    # 评审给的事件仍然列出来（作者要知道欠着什么），只是这一轮不许补
    assert "章末给出倒计时" in prompt


@pytest.mark.asyncio
async def test_editor_still_asks_for_new_events_when_the_chapter_is_short():
    """短稿要扩写，`must_add` 是这一轮的正事，不能一起被压掉。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.reviewer_v2 import run_chapter_editor_edits

    gateway = AsyncMock(return_value=SimpleNamespace(content="", parsed_json={"edits": []}))
    with patch("app.services.reviewer_v2.model_gateway.chat_completion", gateway):
        await run_chapter_editor_edits(
            session=AsyncMock(),
            draft_text=TEXT,
            review=_review_with_evidence(),
            length_plan={"target_words": 2500, "accept_min": 2250, "accept_max": 2750},
        )

    prompt = gateway.await_args_list[0].kwargs["messages"][1]["content"]
    assert "一条事件都不要新增" not in prompt
    assert "至少还要写约" in prompt


def test_retry_without_length_regression_keeps_the_real_fixes():
    """护栏拦下时，摘掉加长的编辑重贴，去重的那几条必须留下。"""
    from app.services.chapter_execution import (
        _refine_guard,
        _retry_without_length_regression,
    )
    from app.services.common import count_words

    # 这一段本来就超上限（目标 30 字），所以「补事件」会让它离区间更远。
    plan = {"target_words": 30, "accept_min": 27, "accept_max": 33}
    draft = TEXT
    parsed = [
        {"check_id": "C6_repeat", "op": "delete", "anchor": "苏晚的膝盖微微一软，这次她自己稳住了。",
         "occurrence": "first", "text": "", "reason": "去重"},
        {"check_id": "C1_event", "op": "insert_after", "anchor": "他听见远处有滴水声，断断续续。",
         "occurrence": "first",
         "text": "他后背撞上砖墙，眼角扫到巷口一只倒地的红漆桶，白漆写的拆字冲上，漆还没干透，电线杆上贴满层层叠叠的黄纸，最上面那张角翘起来，在风里抖。",
         "reason": "补环境物"},
    ]
    edits, _ = parse_edits({"edits": parsed})
    applied = apply_edits(draft, edits)
    report = {"mode": "edits", "parsed": parsed, "edits": applied.applied,
              "skipped": applied.skipped, "applied_checks": applied.applied_checks}

    before_words = count_words(draft)
    assert _refine_guard(before_words, count_words(applied.text), plan), "这一稿本该被护栏拦下"

    retry = _retry_without_length_regression(report, draft, applied.text)
    assert retry is not None
    text, new_report = retry

    assert _refine_guard(before_words, count_words(text), plan) == "", "摘掉加长编辑后应当放行"
    assert "这次她自己稳住了" not in text, "去重的那一条必须生效"
    assert "红漆桶" not in text, "补事件的那一条必须被摘掉"
    assert new_report["length_trimmed"] == 1
    assert any("字数区间" in s.get("skip_reason", "") for s in new_report["skipped"])
