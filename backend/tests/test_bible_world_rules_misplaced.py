"""world_rules 条目「结构错位」的回归测试。

线上实例（2026-11-10 22:52）：模型返回的 world_rules 并不是空的，而是这样一条：

    [{"name": "时间回溯规则", "core_function": "重置时间",
      "activation": "未知", "limitations": ["未知"], "costs": ["未知"],
      "exceptions": []}]

它把 ability_systems 的结构整个抄进了 world_rules 数组。旧归一化只读
`item["rule"]`，读不到就当空条目丢掉 —— 页面于是什么都没有。

这类错位不能靠「猜第一条文本」修复：猜出来的会是能力名，一条**拟定能力**
就此冒充世界的硬规则飞进契约。正确做法是识别结构、计数、报错回灌。
"""

from __future__ import annotations

from app.services import bible

LOG = "logs/llm.jsonl"


def _normalize(world_rules):
    return bible.normalize_bible({"world_rules": world_rules})


def test_ability_shaped_entry_is_not_accepted_as_a_world_rule():
    """能力体系形状的条目：不收，且记账 —— 不能无声无息地消失。"""
    b = _normalize(
        [
            {
                "name": "时间回溯规则",
                "core_function": "重置时间",
                "activation": "未知",
                "limitations": ["未知"],
                "costs": ["未知"],
                "exceptions": [],
            }
        ]
    )
    assert b.world_rules == []
    assert b.misplaced_abilities == 1


def test_misplaced_entry_produces_a_retry_problem():
    b = _normalize([{"name": "时间回溯规则", "core_function": "重置时间"}])
    problems = bible.bible_problems(b)
    assert problems, "错位条目必须让自检报错，否则就是静默丢弃"
    message = problems[0]
    assert "world_rules" in message
    assert "ability_systems" in message
    # 回灌文本要给出正确写法，而不是只说「不行」
    assert "世界是怎样运作的" in message


def test_bare_name_entry_is_not_guessed_into_a_rule():
    """只有 name 的条目也不该被猜成规则正文——那只是能力名，而且不像结构错位。

    它按「空壳」丢弃：不收、不计数，更不该被猜成一条规则。
    """
    b = _normalize([{"name": "时间回溯规则"}])
    assert b.world_rules == []
    assert b.misplaced_abilities == 0


def test_rule_using_renamed_body_key_is_still_read():
    """正文换了键名（text/content/description）是换名，不是错位：照读。"""
    for key in ("text", "content", "description"):
        b = _normalize([{key: "夜晚不得外出", "scope": "全城"}])
        assert len(b.world_rules) == 1, key
        assert b.world_rules[0].rule.value == "夜晚不得外出"
        assert b.misplaced_abilities == 0


def test_rule_with_scope_but_no_body_is_still_dropped():
    """有 scope 没正文：仍是空壳，不该渲染成一行空白，也不算错位计数。"""
    b = _normalize([{"rule": None, "scope": "全城"}])
    assert b.world_rules == []
    assert b.misplaced_abilities == 0


def test_clean_rules_have_no_problems():
    b = _normalize(
        [
            {"rule": "断电后所有电子设备不可用", "scope": "全城"},
            {"rule": "回溯会抹掉被救者当晚的记忆", "scope": "主角与好友"},
        ]
    )
    assert [r.rule.value for r in b.world_rules] == [
        "断电后所有电子设备不可用",
        "回溯会抹掉被救者当晚的记忆",
    ]
    assert bible.bible_problems(b) == []
