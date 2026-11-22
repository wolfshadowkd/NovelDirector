"""Baseline Contract v0（Stage 4 方案）：约束类型纪律 + 可追踪性。

这一阶段最容易犯的错，是把「重要」当成「可机器判定」：把
"幽默与悬疑保持平衡" 编译成 hard/blocking，闸门从此每次提交都拦人，
作者只好把豁免开成常态。测试要钉住的是**类型与判定方式是否匹配**，
而不是规则写得好不好听。
"""

from __future__ import annotations

from app.services import contract_constitution as cc

KERNEL = {
    "story_premise": {"value": "守夜人想用怀表找回妹妹。", "status": "confirmed"},
    "central_conflict": {"value": "守夜人 vs 钟楼。", "status": "confirmed"},
}

BIBLE = {
    "world": {"apocalypse": {"cause": {"value": None, "status": "unknown"}}},
    "ability_systems": [{"name": {"value": "时间回溯手表"}, "core_function": {"value": "回溯一小时"}}],
}


def _rule(**over) -> dict:
    base = {
        "rule_id": "CR-001",
        "category": "world_fact",
        "rule_type": "hard",
        "severity": "blocking",
        "statement": "手表必须具有时间回溯能力。",
        "scope": "全书",
        "condition": None,
        "source_refs": ["bible.ability_systems.core_function"],
        "status": "confirmed",
        "source": "user_input",
        "validation": {"method": "deterministic", "criterion": "出现不可回溯的手表即违反"},
    }
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# 基础形状
# ---------------------------------------------------------------------------
def test_blank_contract_has_the_documented_top_level():
    doc, _ = cc.normalize_contract({})
    assert doc["contract_version"] == "0.1"
    assert doc["contract_type"] == "baseline"
    assert set(doc) == {
        "contract_version",
        "contract_type",
        "compilation_scope",
        "rules",
        "unresolved_constraints",
        "change_policy",
    }
    assert doc["rules"] == []


def test_empty_contract_is_reported_as_a_problem():
    _, problems = cc.normalize_contract({})
    assert any("一条规则都没有" in p["issue"] for p in problems)


def test_rule_carries_every_documented_field():
    doc, _ = cc.normalize_contract({"rules": [_rule()]})
    rule = doc["rules"][0]
    assert set(rule) == {
        "rule_id",
        "category",
        "rule_type",
        "severity",
        "statement",
        "scope",
        "condition",
        "source_refs",
        "status",
        "source",
        "validation",
    }
    assert set(rule["validation"]) == {"method", "criterion"}


def test_incomplete_rule_shows_all_keys_instead_of_crashing():
    """模型漏字段时用它自己的错补：结构绝不能少一个键。"""
    doc, problems = cc.normalize_contract({"rules": [{}]})
    rule = doc["rules"][0]
    assert set(rule) == {
        "rule_id",
        "category",
        "rule_type",
        "severity",
        "statement",
        "scope",
        "condition",
        "source_refs",
        "status",
        "source",
        "validation",
    }
    assert rule["rule_type"] == "soft"
    assert rule["status"] == "proposed"
    assert rule["source"] == "ai_inferred"
    assert rule["validation"]["method"] == "semantic"
    assert any("statement 为空" in p["issue"] for p in problems)


def test_illegal_enum_values_fall_back_to_safe_ones():
    doc, _ = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    category="chapter_pacing",
                    rule_type="blocking",
                    status="approved",
                    source="gpt",
                    validation={"method": "llm"},
                )
            ]
        }
    )
    rule = doc["rules"][0]
    assert rule["category"] == "narrative"
    # 「blocking」不是 rule_type 的合法值 → 退回 soft，severity 也跟着退回
    assert rule["rule_type"] == "soft"
    assert rule["severity"] == "warning"
    assert rule["status"] == "proposed"
    assert rule["source"] == "ai_inferred"
    assert rule["validation"]["method"] == "semantic"


# ---------------------------------------------------------------------------
# severity 与 rule_type：不能让文学判断冒充确定性校验
# ---------------------------------------------------------------------------
def test_soft_cannot_claim_blocking():
    doc, problems = cc.normalize_contract(
        {"rules": [_rule(rule_type="soft", severity="blocking", validation={"method": "semantic"})]}
    )
    assert doc["rules"][0]["severity"] == "warning"
    assert problems == []


def test_manual_validation_cannot_claim_blocking():
    doc, _ = cc.normalize_contract(
        {"rules": [_rule(rule_type="hard", severity="blocking", validation={"method": "manual"})]}
    )
    assert doc["rules"][0]["severity"] == "warning"


def test_hard_deterministic_keeps_blocking():
    doc, problems = cc.normalize_contract({"rules": [_rule()]})
    assert doc["rules"][0]["severity"] == "blocking"
    assert problems == []


def test_unknown_guard_deterministic_can_block():
    """unknown_guard + deterministic 是唯一能合法声明 blocking 的组合之一。"""
    doc, problems = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    rule_id="CR-003",
                    category="unknown",
                    rule_type="unknown_guard",
                    severity="blocking",
                    statement="末世成因尚未确定，不得写成既定事实。",
                    source_refs=["bible.world.apocalypse.cause"],
                    validation={"method": "deterministic", "criterion": "不得写出具体成因"},
                )
            ]
        }
    )
    assert doc["rules"][0]["severity"] == "blocking"
    assert problems == []


def test_coercion_never_upgrades_severity_on_its_own():
    """规整只降级自欺，不替模型提升重要性。

    模型把 unknown_guard 标成 advisory，就是明确说「这条仅供参考」——
    我们照做。悄悄抬成 blocking 会凭空多出一条作者没要求的阻断规则。
    """
    doc, _ = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    category="unknown",
                    rule_type="unknown_guard",
                    severity="advisory",
                    validation={"method": "deterministic", "criterion": "不得写出具体成因"},
                )
            ]
        }
    )
    assert doc["rules"][0]["severity"] == "advisory"


# ---------------------------------------------------------------------------
# 条件约束：范围不能丢，也不能被悄悄升级为永久
# ---------------------------------------------------------------------------
def test_conditional_without_condition_is_a_problem():
    doc, problems = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    rule_type="conditional",
                    severity="warning",
                    condition=None,
                    statement="好友现阶段无法被救回。",
                )
            ]
        }
    )
    assert doc["rules"][0]["rule_type"] == "conditional"
    assert any("没有 condition" in p["issue"] for p in problems)


def test_conditional_with_condition_is_clean():
    _, problems = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    rule_type="conditional",
                    severity="warning",
                    condition="仅限第一卷、手表代价未被抵消之前",
                )
            ]
        }
    )
    assert problems == []


# ---------------------------------------------------------------------------
# 读者承诺不能是世界硬规则
# ---------------------------------------------------------------------------
def test_reader_promise_cannot_be_hard():
    _, problems = cc.normalize_contract(
        {"rules": [_rule(category="reader_promise", rule_type="hard")]}
    )
    assert any("读者承诺不能编译成 hard" in p["issue"] for p in problems)


# ---------------------------------------------------------------------------
# 未知保护：不许写成永久事实
# ---------------------------------------------------------------------------
def test_unknown_guard_may_not_assert_an_absolute_fact():
    _, problems = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    category="unknown",
                    rule_type="unknown_guard",
                    statement="好友永远不可能获救。",
                    validation={"method": "deterministic", "criterion": "永远不能救回好友"},
                )
            ]
        }
    )
    assert any("绝对禁令" in p["issue"] for p in problems)


def test_unknown_guard_scoped_to_current_stage_is_fine():
    _, problems = cc.normalize_contract(
        {
            "rules": [
                _rule(
                    category="unknown",
                    rule_type="unknown_guard",
                    statement="第一阶段内好友无法获救，且不揭示原因。",
                    validation={"method": "semantic", "criterion": "第一阶段不得写出获救情节"},
                )
            ]
        }
    )
    assert problems == []


# ---------------------------------------------------------------------------
# 可追踪：source_refs 必须落得到真实字段
# ---------------------------------------------------------------------------
def test_rule_without_source_refs_is_rejected():
    _, problems = cc.normalize_contract({"rules": [_rule(source_refs=[])]})
    assert any("没有 source_refs" in p["issue"] for p in problems)


def test_ref_to_a_group_is_allowed():
    doc, _ = cc.normalize_contract({"rules": [_rule(source_refs=["bible.ability_systems"])]})
    kp = cc.kernel_paths(KERNEL)
    bp = cc.bible_paths(BIBLE)
    assert cc._ref_problems(doc, {"rules": [{"source_refs": ["bible.ability_systems"]}]}, kp, bp) == []


def test_fabricated_ref_is_caught():
    raw = {"rules": [{"rule_id": "CR-009", "source_refs": ["bible.nonsense"]}]}
    doc, _ = cc.normalize_contract(raw)
    kp = cc.kernel_paths(KERNEL)
    bp = cc.bible_paths(BIBLE)
    problems = cc._ref_problems(doc, raw, kp, bp)
    assert any("bible.nonsense" in p["issue"] for p in problems)


def test_refs_pointing_at_kernel_are_recognized():
    kp = cc.kernel_paths(KERNEL)
    bpo = cc.bible_paths(BIBLE)
    assert cc._ref_exists("kernel.story_premise", kp, bpo)
    assert cc._ref_exists("kernel.story_premise.value", kp, bpo)
    assert not cc._ref_exists("kernel.unknown_field", kp, bpo)


def test_bible_paths_strip_array_indexes():
    """作者调整能力顺序不该让引用断掉。"""
    paths = cc.bible_paths({"ability_systems": [{"name": {"value": "手表"}}]})
    assert "bible.ability_systems.name" in paths
    assert not any(".0" in p for p in paths)


def test_duplicate_rule_ids_are_rejected():
    _, problems = cc.normalize_contract({"rules": [_rule(), _rule(statement="另一条")]})
    assert any("rule_id 重复" in p["issue"] for p in problems)
