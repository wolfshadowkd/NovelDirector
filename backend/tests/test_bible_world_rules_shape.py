"""world_rules 页面的形状契约：「LLM 给了非空数据，页面却空白」的回归测试。

线上症状：模型返回的 world_rules 非空，Bible 页面「世界规则」一栏却只有一行
「尚未确定」。

根因是归一化只看三段式的 `value` 键：模型换了键名（`text`/`description`）、
把列表整体包成 `{value, status, source}`、或写出空壳条目时，内容要么被丢掉，
要么被迭代成 dict 的**键名**（凭空多出 value/status/source 三条规则）。

这一组按「形状 → 读出来应该是什么」逐条钉住，防止再有人把读取逻辑改回
裸 `.get("value")`。
"""

from __future__ import annotations

from app.services import bible


def rules_for(payload) -> list:
    return bible.normalize_bible({"world_rules": payload}).world_rules


def test_plain_string_list_keeps_every_rule():
    rules = rules_for(["夜晚不得外出", "资源按人头分配"])
    assert [r.rule.value for r in rules] == ["夜晚不得外出", "资源按人头分配"]
    # 模型给的是内容、没人确认过：状态必须是 proposed，不能冒充 confirmed
    assert all(r.rule.status == "proposed" and r.rule.source == "ai_inferred" for r in rules)


def test_single_layer_object_keeps_rule_and_scope():
    rules = rules_for([{"rule": "夜晚不得外出", "scope": "全城"}])
    assert len(rules) == 1
    assert rules[0].rule.value == "夜晚不得外出"
    assert rules[0].scope.value == "全城"


def test_renamed_keys_are_not_dropped():
    """模型把 value 写成 text / description：内容还在，就得读出来。"""
    rules = rules_for([{"rule": {"text": "夜晚不得外出"}, "scope": {"description": "全城"}}])
    assert len(rules) == 1
    assert rules[0].rule.value == "夜晚不得外出"
    assert rules[0].scope.value == "全城"


def test_three_part_field_preserves_status_and_source():
    rules = rules_for(
        [
            {
                "rule": {"value": "夜晚不得外出", "status": "confirmed", "source": "user_input"},
                "scope": {"value": "全城", "status": "proposed", "source": "ai_inferred"},
            }
        ]
    )
    assert rules[0].rule.status == "confirmed"
    assert rules[0].rule.source == "user_input"


def test_list_wrapped_in_a_field_is_unwrapped_not_iterated_as_keys():
    """{"value": [...], "status": ...} 若被直接迭代，会凭空造出 value/status/source 三条。"""
    rules = rules_for(
        {
            "value": ["夜晚不得外出", "资源按人头分配"],
            "status": "confirmed",
            "source": "user_input",
        }
    )
    assert [r.rule.value for r in rules] == ["夜晚不得外出", "资源按人头分配"]
    assert "value" not in [r.rule.value for r in rules]


def test_empty_shell_entries_are_dropped():
    """rule 为空、scope 有值的条目是一条不存在的规则，不该渲染成一行空白。"""
    rules = rules_for(
        [
            {"rule": {"value": None, "status": "unknown"}, "scope": {"value": "全城"}},
            {"rule": "真正的规则", "scope": "全城"},
        ]
    )
    assert [r.rule.value for r in rules] == ["真正的规则"]


def test_a_bare_string_is_one_rule_not_characters():
    rules = rules_for("夜晚不得外出")
    assert len(rules) == 1
    assert rules[0].rule.value == "夜晚不得外出"


def test_empty_input_yields_no_rules():
    assert rules_for([]) == []
    assert rules_for(None) == []
    assert rules_for("") == []


def test_deferred_list_stays_empty_and_does_not_error():
    """deferred 表示「阶段不对，先不建」——读出来是空列表，不是异常。"""
    assert rules_for({"value": None, "status": "deferred", "source": None}) == []
