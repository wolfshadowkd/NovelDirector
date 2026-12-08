"""Story Contract：创作规则纪律 + 可追踪性。

这一阶段最容易犯的错，是把「重要」当成「可机器判定」：把
"幽默与悬疑保持平衡" 编译成 mandatory/blocking，闸门从此每次提交都拦人，
作者只好把豁免开成常态。测试要钉住的是**类型与判定方式是否匹配**，
而不是规则写得好不好听。

另外两条同样关键：
1. 契约不存剧情规划：章节路标、钩子、伏笔窗口一条都不该出现；
2. AI 推断不能变硬约束：`source: inferred` 的规则永远是 principle，
   作者确认前也永远是 proposed。
"""

from __future__ import annotations

from app.services.arch_v2 import contract_constitution as cc

KERNEL = {
    "story_identity": {"primary_genre": "末世", "narrative_tone": ["冷峻"]},
    "story_premise": "守夜人想用怀表找回妹妹。",
    "creative_boundaries": {"must_preserve": ["妹妹不知道自己被困"], "must_avoid": []},
}

GENESIS = {
    "opening_option_id": "A",
    "opening_label": "钟楼停摆的瞬间",
    "state": {"starting_location": {"location_id": "loc_clock"}},
}

BIBLE = {
    "world_rules": ["回溯只能回拨一小时"],
    "ability_systems": [{"name": {"value": "时间回溯手表"}, "core_function": {"value": "回溯一小时"}}],
}

PATHS = cc._source_paths(KERNEL, GENESIS, BIBLE)


def _rule(**over) -> dict:
    base = {
        "id": "CR-001",
        "rule": "手表必须具有时间回溯能力。",
        "level": "mandatory",
        "rationale": "循环推理链依赖这条设定。",
        "source": "bible",
        "source_reference": ["bible.ability_systems.core_function"],
        "override_policy": "只能在圣经里修订，契约随之重编译。",
    }
    base.update(over)
    return base


def _doc(*rules: dict, category: str = "world_and_canon", **over) -> dict:
    document = {
        "contract_version": "1.0",
        "lifecycle_status": "draft",
        "contract_purpose": "守住循环规则。",
        "narrative_constraints": {category: list(rules) or [_rule()]},
        "unresolved_constraints": [],
        "change_policy": {},
    }
    document.update(over)
    return document


def _normalize(raw: dict) -> tuple[dict, list[dict]]:
    return cc.normalize_contract(raw, kernel=KERNEL, genesis=GENESIS, bible=BIBLE)


def _flat(doc: dict) -> list[dict]:
    return [rule for entries in doc["narrative_constraints"].values() for rule in entries]


def _issues(problems: list) -> list[str]:
    """规整产出的问题可能是纯文本（服务层）或 `{rule_id, issue}`（接口层）。"""
    return [p if isinstance(p, str) else str(p.get("issue") or "") for p in problems]


# ---------------------------------------------------------------------------
# 基础形状
# ---------------------------------------------------------------------------


def test_blank_contract_has_the_documented_top_level():
    doc, _ = cc.normalize_contract({})
    assert doc["contract_version"] == "1.0"
    assert doc["contract_type"] == "baseline"
    assert set(doc) == {
        "contract_version",
        "contract_type",
        "lifecycle_status",
        "contract_purpose",
        "compilation_scope",
        "narrative_constraints",
        "conflict_resolution",
        "unresolved_constraints",
        "change_policy",
    }
    # 空契约不在这里报错：规整只管形状，「编译结果为空」由 compile_contract 判。
    assert doc["narrative_constraints"] == {}


def test_rule_carries_every_documented_field():
    doc, _ = _normalize(_doc())
    rule = _flat(doc)[0]
    assert set(rule) == {
        "rule_id",
        "category",
        "rule",
        "level",
        "rationale",
        "source",
        "source_reference",
        "override_policy",
        "layer",
        "severity",
        "validation",
        "judge",
        "params",
        "enforceable",
        "status",
    }
    assert set(rule["validation"]) == {"method", "criterion"}


def test_incomplete_rule_shows_all_keys_instead_of_crashing():
    """模型漏字段时用它自己的默认补：结构绝不能少一个键。"""
    doc, _ = _normalize(_doc({"rule": "守夜人不得放弃找回妹妹。"}))
    rule = _flat(doc)[0]
    assert rule["level"] == "principle"
    assert rule["status"] == "proposed"
    # mandatory 被降成 principle 时没有硬来源，判定器绑不上，方法自然落到语义。
    assert rule["validation"]["method"] == "semantic"
    assert rule["rule"] == "守夜人不得放弃找回妹妹。"


def test_empty_categories_are_dropped():
    """没写的分类不出现：契约不该用空数组撑场面。"""
    doc, _ = _normalize(_doc())
    assert set(doc["narrative_constraints"]) == {"world_and_canon"}


def test_unknown_category_falls_back_to_narrative_expression():
    doc, _ = _normalize({"narrative_constraints": {"chapter_pacing": [_rule()]}})
    assert set(doc["narrative_constraints"]) == {"narrative_expression"}


# ---------------------------------------------------------------------------
# 等级与闸门强度
# ---------------------------------------------------------------------------


def test_mandatory_with_judge_blocks():
    doc, problems = _normalize(_doc(_rule(rule="手表持有状态不得与已提交事实矛盾。")))
    rule = _flat(doc)[0]
    assert rule["level"] == "mandatory"
    assert rule["layer"] == "hard"
    assert rule["severity"] == "blocking"
    assert rule["enforceable"] is True


def test_mandatory_without_judge_is_only_a_warning():
    # 「回溯」会命中时间线判定器，这里刻意用一句判不了的话。
    doc, problems = _normalize(_doc(_rule(rule="全书必须读起来顺畅。")))
    rule = _flat(doc)[0]
    assert rule["level"] == "mandatory"
    assert rule["layer"] == "hard"
    # 没有确定性判定器的强制规则不能冒充阻断。
    assert rule["severity"] == "warning"
    assert any("没有确定性判定器" in p for p in _issues(problems))


def test_principle_requires_exemption_and_never_blocks():
    doc, _ = _normalize(_doc(_rule(level="principle", rule="手表持有者死亡后不得继续持有。")))
    rule = _flat(doc)[0]
    assert rule["layer"] == "structural"
    assert rule["severity"] == "warning"
    assert rule["enforceable"] is True


def test_preference_is_advisory():
    doc, _ = _normalize(_doc(_rule(level="preference")))
    rule = _flat(doc)[0]
    assert rule["layer"] == "preference"
    assert rule["severity"] == "advisory"
    assert rule["enforceable"] is False


def test_model_cannot_declare_its_own_layer_or_severity():
    """`layer` / `severity` 由编译器绑定：模型自填 blocking 只会在文档里被改写。"""
    doc, _ = _normalize(
        _doc(_rule(level="preference", layer="hard", severity="blocking"))
    )
    rule = _flat(doc)[0]
    assert rule["layer"] == "preference"
    assert rule["severity"] == "advisory"


# ---------------------------------------------------------------------------
# AI 推断不能变成硬约束
# ---------------------------------------------------------------------------


def test_inferred_mandatory_is_downgraded_to_principle():
    doc, problems = _normalize(
        _doc(_rule(source="inferred", source_reference=[], level="mandatory"))
    )
    rule = _flat(doc)[0]
    assert rule["level"] == "principle"
    assert rule["layer"] == "structural"
    assert any("已从 mandatory 降为 principle" in p for p in _issues(problems))


def test_rules_are_proposed_until_the_author_confirms():
    doc, _ = _normalize(_doc())
    assert doc["lifecycle_status"] == "draft"
    assert all(rule["status"] == "proposed" for rule in _flat(doc))


# ---------------------------------------------------------------------------
# 契约里不出现剧情规划
# ---------------------------------------------------------------------------


def test_contract_never_holds_chapter_planning():
    """章节路标、钩子、伏笔窗口属于 Planning：字段表里根本没有它们的落点。"""
    doc, _ = _normalize(
        _doc(
            _rule(
                rule="第 3 章必须让主角拿到手表。",
                source="bible",
                source_reference=["bible.ability_systems"],
                waypoints=["拿到手表"],
                hook_type="cliffhanger",
                plant_by_chapter=3,
            )
        )
    )
    rule = _flat(doc)[0]
    assert set(rule).isdisjoint({"waypoints", "hook_type", "plant_by_chapter"})


# ---------------------------------------------------------------------------
# 可追踪：source_reference 必须落得到真实字段
# ---------------------------------------------------------------------------


def test_ref_to_a_group_is_allowed():
    doc, problems = _normalize(_doc(_rule(source_reference=["bible.ability_systems"])))
    assert _flat(doc)[0]["source_reference"] == ["bible.ability_systems"]
    assert problems == []


def test_fabricated_ref_is_caught():
    doc, problems = _normalize(_doc(_rule(source_reference=["bible.nonsense"])))
    assert any("bible.nonsense" in p for p in _issues(problems))
    assert _flat(doc)[0]["source_reference"] == []


def test_refs_pointing_at_kernel_and_genesis_are_recognized():
    assert cc._ref_exists("kernel.story_premise", PATHS)
    assert cc._ref_exists("genesis.opening_label", PATHS)
    assert not cc._ref_exists("kernel.unknown_field", PATHS)


def test_bible_paths_strip_array_indexes():
    """作者调整能力顺序不该让引用断掉。"""
    assert "bible.ability_systems.name" in PATHS
    assert not any(".0" in p for p in PATHS)


def test_inferred_rule_may_skip_the_source_reference():
    """推断出来的规则没有来源字段可引，不该报「引用不存在的字段」。"""
    _, problems = _normalize(
        _doc(_rule(source="inferred", source_reference=[], level="principle"))
    )
    assert problems == []


# ---------------------------------------------------------------------------
# 去重与冲突处理
# ---------------------------------------------------------------------------


def test_the_same_rule_in_two_categories_is_kept_once():
    raw = _doc()
    raw["narrative_constraints"]["causality"] = [_rule()]
    doc, _ = _normalize(raw)
    assert len(_flat(doc)) == 1


def test_conflict_resolution_comes_from_the_code_matrix():
    """模型给的内容只能追加，通用优先级由代码补齐。"""
    doc, _ = _normalize(
        _doc(conflict_resolution={"exception_rules": ["本书允许主角撒谎。"]})
    )
    resolution = doc["conflict_resolution"]
    assert "本书允许主角撒谎。" in resolution["exception_rules"]
    assert any("人物错误认知" in rule for rule in resolution["exception_rules"])
    assert resolution["priority_principles"]
    assert resolution["user_authorization_required"]
