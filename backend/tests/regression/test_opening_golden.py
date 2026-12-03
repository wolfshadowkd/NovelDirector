"""黄金开篇回归基线（v4.0 §13）。

这份文件把 2026-11-23 那次运行变成**永久反例**：它是一份已经知道有病的稿子，
任何一版系统都必须能把它判出来。只要这里有一条断言变绿了（不再报错），
说明对应的闸门失效了。

为什么不用真跑整条流水线：那需要真实模型、84 分钟、169k token。CI 里跑不起，
也不该跑——**闸门是确定性的**，用固定输入直接喂它才有意义。
真跑整条链的验收放在 §12 的人工验收清单里。
"""

from __future__ import annotations

import re

import pytest

from app.schemas.execution_v3 import CheckItem
from app.services.cold_reader import ColdReaderOutput, cold_verdict
from app.services.quality.gate import decide, route
from app.services.quality.metrics import check_metrics, dialogue_ratio, simile_density
from app.services.quality.opening_gate import check_opening_contract

# ---------------------------------------------------------------------------
# 反例 1：Bible 全空
# ---------------------------------------------------------------------------
#: 日志原样：power_systems=[]、locations=[]、factions=[]、手表 physical_appearance=null、
#: 三个核心谜题 truth_summary 全 null。于是正文只能现编"应急灯 + 屏幕频率"。
GOLDEN_BAD_BIBLE = {
    "world": {"background": "末世废土，极寒极暗"},
    "power_systems": [],
    "factions": [],
    "locations": [],
    "key_items": [
        {
            "item_id": "item_watch",
            "name": "旧手表",
            "physical_appearance": None,
            "inherent_properties": "能让时间倒退",
        }
    ],
    "characters": [
        {
            "character_id": "char_mc",
            "name": "林巡",
            "role_tier": "protagonist",
            "gender": "男",
            "age": "27",
            "appearance": "瘦，指节有旧伤",
        }
    ],
    "mystery_registry": [
        {"mystery_id": "mys_01", "title": "手表从哪来", "reveal_stage": "mid", "truth_summary": None},
        {"mystery_id": "mys_02", "title": "末世真相", "reveal_stage": "late", "truth_summary": None},
        {"mystery_id": "mys_03", "title": "顾言为什么留下", "reveal_stage": "early", "truth_summary": None},
    ],
}

GOLDEN_KERNEL = {"story_identity": {"narrative_mechanisms": ["时间回溯"]}}


def test_golden_bad_bible_is_caught():
    """空 Bible 必须被拦下——这是"末世里的科幻应急灯"的源头。"""
    from app.services.quality.bible_gate import check_bible

    errs = check_bible(GOLDEN_BAD_BIBLE, GOLDEN_KERNEL)
    joined = "\n".join(errs)
    assert len(errs) >= 5, f"至少该报 5 处，实际 {len(errs)}：\n{joined}"
    assert "power_systems" in joined
    assert "truth_summary" in joined
    assert "地点" in joined
    assert "factions" in joined
    assert "physical_appearance" in joined


# ---------------------------------------------------------------------------
# 反例 2：开篇蓝图没有槽位、章节过长
# ---------------------------------------------------------------------------


def test_golden_bad_opening_blueprint_is_caught():
    """arc_01 只有"建立关系/铺垫"，没有 W 槽位——黄金三章就是这么丢的。"""
    from app.schemas.arc_blueprint import ArcBlueprintV3

    bp = ArcBlueprintV3.model_validate(
        {
            "target_arc_id": "arc_01",
            "arc_summary": "开篇单元",
            "chapters": [
                {
                    "chapter_no": 1,
                    "working_title": "第一百次天亮",
                    "chapter_goal": "建立关系、铺垫世界观，让读者熟悉避难所日常",
                    "entry_premise": "林巡在避难所里清点物资",
                    "active_conflict_and_pressure": "物资见底，没有人愿意先开口",
                    "estimated_turns": 2,
                    "director_freedom_space": "允许自由设计找物资的方式",
                    "gravity_pull": {"target_state": "找到一点吃的", "why_it_matters": "活下去"},
                    "waypoints": [
                        {"waypoint_id": "wp_1", "order": 1, "objective": "主角在避难所里找吃的"},
                        {"waypoint_id": "wp_2", "order": 2, "objective": "和顾言随口聊几句"},
                    ],
                    "exit_hook": {"hook_type": "cliffhanger", "hook_target": "气氛有些不对"},
                }
            ],
        }
    )
    errs = check_opening_contract(bp)
    joined = "\n".join(errs)
    assert errs, "无槽位、纯铺垫的开篇必须被拦下"
    assert "W1" in joined or "槽位" in joined
    assert "铺垫" in joined or "钩子" in joined or "时钟" in joined


# ---------------------------------------------------------------------------
# 反例 3：正文指标
# ---------------------------------------------------------------------------
#: 日志实测：1791 汉字里 24 个"像"（每 75 字一个）、对白仅 339 字（19%）、事件 0 个。
GOLDEN_BAD_PROSE = (
    "他像一只被困在铁皮里的老鼠，像所有在末世里挣扎的人一样。"
    "他摸黑走到冷柜前，像在摸一个不确定的答案。"
    "冷柜像一口棺材，里面什么都没有。"
    "他笑了一下，像在笑自己。"
    "顾言没接话，眼睛像两潭死水。"
    "黑暗像潮水一样漫上来，像要把他整个人吞掉。"
    "他又像刚才那样摸索了一遍，像什么都没发生过。"
    "他想起自己像一块被反复擦拭的玻璃，像随时会碎。"
    "风声像有人在哭，像很久以前的那个夜晚。"
    "他坐下，像一个终于认输的人。"
    "空罐滚落下来，像一句迟到的嘲讽。"
    "他抬头，像在等一个不会来的答案。"
)


def test_golden_bad_prose_fails_metrics():
    density = simile_density(GOLDEN_BAD_PROSE)
    assert density > 2.5, f"这份稿子的比喻密度应该爆表，实际 {density}"
    ratio = dialogue_ratio(GOLDEN_BAD_PROSE)
    assert ratio < 0.22, f"对白占比应该远低于 0.22，实际 {ratio}"
    # 阈值只认契约：`check_metrics` 不再自带一份硬编码兜底（见 metrics.py 注释）。
    # 作者没在契约里提风格要求，就没人有权用 22% 这个数拦稿。
    contract = {
        "style_and_tone_guard": {
            "thresholds": {
                "mixed": {"simile_per_500": 2.5, "dialogue_ratio": 0.22, "min_events": 3}
            }
        }
    }
    problems = check_metrics(
        GOLDEN_BAD_PROSE, chapter_type="mixed", event_count=0, contract=contract
    )
    assert problems, "指标不合格必须被报出来"


def test_bad_prose_is_not_judged_without_a_contract():
    """没有契约就没有风格要求：不判，而不是偷偷套平台默认值。"""
    assert check_metrics(GOLDEN_BAD_PROSE, chapter_type="mixed", event_count=0) == []



def test_golden_bad_prose_has_no_clock_in_tail():
    """章末 100 字里没有"还有多久"，读者不知道该紧张什么。"""
    tail = GOLDEN_BAD_PROSE[-200:]
    assert not re.search(r"\d+\s*(分钟|小时|秒)", tail)
    assert "还剩" not in tail


# ---------------------------------------------------------------------------
# 反例 4：三案同构
# ---------------------------------------------------------------------------


def test_golden_identical_options_are_rejected():
    """日志里三案的 strategy_type 不同，骨架完全一样。"""

    class _Opt:
        def __init__(self, oid, title):
            self.option_id = oid
            self.title = title
            self.opposition = None
            self.cost_paid = None
            self.divergence = None

    from app.services.story_pressure import validate_matrix

    opts = [
        _Opt("A", "摸索 → 找到空罐 → 自嘲 → 顾言没接话"),
        _Opt("B", "摸索 → 发现虫蛀罐头 → 自嘲 → 顾言推了推"),
        _Opt("C", "摸索 → 瞥见痕迹 → 自嘲 → 顾言没接话"),
    ]
    errs = validate_matrix(opts)
    assert len(errs) >= 3, "三案都缺矩阵字段，必须逐条报错"
    assert any("未从矩阵取" in e for e in errs)


# ---------------------------------------------------------------------------
# 反例 5：闸门与冷读者的判决
# ---------------------------------------------------------------------------


def test_golden_chapter_verdict_is_reject():
    """事件为 0 + 没有钩子 → 不是改稿能救的，判 REJECT。"""
    failed = {"C1_hook", "C3_event", "C4_mechanism", "C6_repeat"}
    assert decide(failed) == "REJECT"
    # 病灶横跨蓝图与文字两层时，必须回最上游
    assert route(failed) == "blueprint"


def test_golden_chapter_is_unreadable_by_cold_reader():
    """冷读者是最后一道：这份稿子读完说不出发生了什么。"""
    output = ColdReaderOutput(
        continue_after_300=2,
        one_line_summary="说不出来",
        protagonist_want="不知道",
        opposition="不知道",
        binge_intent=1,
        ai_smell_quotes=["像一口棺材", "像潮水一样", "像一句迟到的嘲讽"],
        why="一直在摸黑找东西，没看出要找什么，也没看出谁会来",
    )
    assert cold_verdict(output) == "REJECT"


def test_evidence_must_be_verbatim():
    """编造证据的 review 判无效——这一条消灭评分漂移。"""
    from app.services.quality.gate import validate_evidence

    fabricated = [
        CheckItem(check_id="C4_mechanism", passed=False, evidence="他按下表盘，时间倒回六小时")
    ]
    assert validate_evidence(fabricated, GOLDEN_BAD_PROSE), "正文里没有这句，必须判无效"


@pytest.mark.parametrize("check_id", ["C1_hook", "C3_event"])
def test_hook_and_event_failures_are_fatal(check_id):
    """没有钩子或没有事件 → REJECT（不是改稿能救的）。"""
    assert decide({check_id}) == "REJECT"


@pytest.mark.parametrize("check_id", ["C2_agency", "C4_mechanism"])
def test_other_hard_failures_rewrite(check_id):
    """其余硬项失败 → REWRITE（回上游重出，不是整章报废）。"""
    assert decide({check_id}) == "REWRITE"
