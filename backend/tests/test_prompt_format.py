"""提示词序列化（紧凑 DSL）与预算回归测试。

两个目的：
1. **无损**：DSL 渲染不能丢字段、不能丢值。任何"省 token"如果以丢信息为代价，
   都是把 bug 提前到了下游。
2. **预算**：每个节点的提示词长度有上限。没有这条，几次迭代之后输入又会悄悄
   长回两万 token——而"变慢了"永远追不到具体是哪次改动造成的。
"""

from __future__ import annotations

import json

import pytest

from app.services.prompt_format import (
    compact_json,
    estimate_tokens,
    prune_bible_for_prompt,
    render_block,
    render_inline,
    render_title_block,
)


# ---------------------------------------------------------------------------
# 1. 渲染：无损 + 确定性
# ---------------------------------------------------------------------------


def _walk_leaves(value, prefix=""):
    """把任意结构摊平成 {路径: 叶子值}，用于逐字段比对。"""
    out = {}
    if isinstance(value, dict):
        for k, v in value.items():
            out.update(_walk_leaves(v, f"{prefix}.{k}"))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out.update(_walk_leaves(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = value
    return out


def test_render_block_keeps_every_non_empty_leaf():
    doc = {
        "characters": [
            {"character_id": "char_1", "name": "陈屿", "age": 24, "tags": ["克己", "寡言"]},
            {"character_id": "char_2", "name": "苏晚", "age": 23},
        ],
        "nested": {"deep": {"deeper": "值"}},
        "empty_list": [],
        "empty_str": "",
        "none_value": None,
        "flag": False,
        "count": 0,
    }
    text = render_block(doc)

    for leaf in ("char_1", "陈屿", "24", "克己", "寡言", "苏晚", "值"):
        assert leaf in text, f"丢了叶子 {leaf}"
    # 空值省略，但 0 与 false **不能**省略——它们是真实取值
    assert "- flag: false" in text
    assert "- count: 0" in text
    assert "empty_list" not in text


def test_render_block_is_deterministic_regardless_of_dict_order():
    a = {"b": 2, "a": 1, "c": {"z": 26, "y": 25}}
    b = {"c": {"y": 25, "z": 26}, "a": 1, "b": 2}
    assert render_block(a) == render_block(b)


def test_render_block_prefers_id_as_record_head():
    """ID 放行首能降低「输出时用名字代替 ID」的概率。"""
    text = render_block({"characters": [{"character_id": "char_protagonist", "name": "陈屿"}]})
    assert "char_protagonist: name=陈屿" in text


def test_render_block_handles_json_strings():
    """断点/快照里文档可能被存成 JSON 字符串，不能整段退化成一行字面量。"""
    text = render_block('{"a": 1, "b": [1, 2]}')
    assert "- a: 1" in text
    assert "- b: 1 / 2" in text


def test_render_block_empty_returns_placeholder():
    assert render_block(None) == "（空）"
    assert render_block([]) == "（空）"


def test_render_inline_is_single_line():
    text = render_inline({"char_1": "陈屿", "char_2": "苏晚", "dropped": None})
    assert "\n" not in text
    assert text == "char_1=陈屿, char_2=苏晚"


def test_render_title_block_prefixes_heading():
    assert render_title_block("人物", {"a": 1}).startswith("## 人物\n- a: 1")


def test_compact_json_has_no_whitespace():
    text = compact_json({"b": [1, 2], "a": {"c": 3}})
    assert text == '{"a":{"c":3},"b":[1,2]}'
    assert " " not in text and "\n" not in text


def test_dsl_is_smaller_than_indented_json():
    doc = {
        "characters": [
            {
                "character_id": f"char_{i}",
                "name": f"角色{i}",
                "appearance": "深蓝夹克，右眼角一道细疤",
                "speech_style": "短句，克制",
                "persona_tags": [],
            }
            for i in range(6)
        ]
    }
    old = estimate_tokens(json.dumps(doc, ensure_ascii=False, indent=2))
    new = estimate_tokens(render_block(doc))
    assert new < old * 0.7, f"紧凑块只省了 {100 * (1 - new / old):.0f}%"


# ---------------------------------------------------------------------------
# 2. Bible 镜像字段裁剪
# ---------------------------------------------------------------------------


def test_prune_bible_drops_mirror_fields():
    bible = {
        "power_systems": [
            {
                "system_id": "ps_1",
                "core_mechanic": "回到十秒前",
                "core_function": "回到十秒前",
                "hard_rules": ["不能连续使用"],
                "limitations_and_costs": ["不能连续使用"],
                "tier_system": [{"tier_name": "初阶"}],
                "tiers_or_stages": ["初阶"],
            }
        ],
        "factions": [{"faction_id": "f1", "doctrine": "秩序", "stance_and_goal": "秩序"}],
        "locations": [
            {
                "location_id": "l1",
                "terrain_and_climate": "潮湿",
                "strategic_value": "有净水",
                "features": "潮湿；有净水",
            }
        ],
    }
    pruned = prune_bible_for_prompt(bible)
    ps = pruned["power_systems"][0]
    # core_function 是 core_mechanic 的历史镜像别名；limitations_and_costs 是独立
    # 的「代价」字段，不再和 hard_rules 互为镜像，必须原样喂给模型。
    assert "core_function" not in ps
    assert ps["limitations_and_costs"] == ["不能连续使用"]
    assert "tiers_or_stages" not in ps
    assert ps["core_mechanic"] == "回到十秒前"
    assert "stance_and_goal" not in pruned["factions"][0]
    # features 是 terrain_and_climate + strategic_value 的旧拼串副本，正本在就删。
    assert "features" not in pruned["locations"][0]
    # 不是镜像的字段必须留着：阵营类型/势力范围是独立信息
    assert pruned["factions"][0]["doctrine"] == "秩序"


def test_prune_bible_keeps_mirror_when_canonical_is_missing():
    """只在正本存在时才删副本，否则就是真的丢信息。"""
    bible = {"power_systems": [{"system_id": "ps_1", "core_function": "只有这个字段"}]}
    pruned = prune_bible_for_prompt(bible)
    assert pruned["power_systems"][0]["core_function"] == "只有这个字段"


def test_prune_bible_does_not_mutate_input():
    bible = {"power_systems": [{"core_mechanic": "m", "core_function": "m"}]}
    prune_bible_for_prompt(bible)
    assert "core_function" in bible["power_systems"][0]


# ---------------------------------------------------------------------------
# 3. 预算回归
# ---------------------------------------------------------------------------


def test_prompt_budget_within_limits():
    """每个节点的提示词预算。

    上限按"当前值 + 15% 余量"设定。加内容时应当主动调这个数字——那一步的思考
    （"这个字段真的值得 300 token 吗"）正是这个测试存在的意义。
    """
    from scripts.prompt_budget import collect

    budgets = {
        # 幕改成「1 条当前幕 + 至多 4 条升级层级」：写清了升级层级不该带
        # entry_leverage / soft_span，并拒绝把全书章数摊到各幕里。
        "architecture": 4700,
        # 骨架提示词新增：生命周期 stage（active/inactive）、后备实体抽取规则、
        # 2~3 连通地点、影子上的位接口。开局舞台硬性构成变多，预算跟着上调。
        "bible_blueprint": 7800,
        "director": 3200,
        "contract": 2600,
        "genesis": 2300,
        "opening": 1800,
        "strategy": 1200,
        "reviewer": 900,
    }
    data = collect()
    over = []
    for name, limit in budgets.items():
        row = data.get(name) or {}
        assert "error" not in row, f"{name} 渲染失败：{row.get('error')}"
        total = int(row["total_tokens"])
        if total > limit:
            over.append(f"{name}: {total} > {limit}")
    assert not over, "提示词超出预算：" + "；".join(over)


def test_reviewer_prompt_has_no_score_contradiction():
    """铁律说「不要打分」，输出格式就不能要求 scores。

    同一份请求里既禁止又要求，小模型会在 <think> 里反复核对到底要不要打分——
    日志里那次 32,766 思考 token 的截断就有它一份。
    """
    from app.services.quality.gate import build_checklist_prompt
    from app.services.reviewer_v2 import REVIEWER_V3_SYSTEM_PROMPT

    assert "不要打分" in REVIEWER_V3_SYSTEM_PROMPT
    prompt = build_checklist_prompt()
    assert "scores" not in prompt
    assert "hook_and_cliffhanger" not in prompt


def test_architecture_prompt_drops_duplicated_tail_requirements():
    """User 末尾不再复述 System 已经说过的「按 System Prompt 生成」「输出 JSON」。"""
    from app.services.architecture import build_architecture_prompt

    prompt = build_architecture_prompt(kernel={"logline": "x"}, bible=None, contract=None, opening=None, genesis=None)
    assert "按 System Prompt 定义的字段和规则生成" not in prompt
    assert "输出符合规定结构的 JSON" not in prompt


def test_architecture_prompt_drops_initialization_manifest():
    """8 条 "initialized" 对"架构怎么搭"零信息量。"""
    from app.services.architecture import build_architecture_prompt

    prompt = build_architecture_prompt(
        kernel={"logline": "x"},
        bible=None,
        contract=None,
        opening=None,
        genesis={"state_id": "s0", "initialization_manifest": [{"domain": "d1", "status": "initialized"}]},
    )
    assert "initialization_manifest" not in prompt
    assert "state_id" in prompt


def test_bible_prompt_does_not_repeat_system_rules():
    """Bible 的 user 提示词只补 System 没给的上下文，不再复述字段规则。"""
    from app.services.bible_pipeline import BibleContext, build_blueprint_prompt

    ctx = BibleContext(
        kernel={"logline": "x"},
        genre_primary="都市",
        platform_id="qidian",
        user_supplement="",
        constraints="",
    )
    prompt = build_blueprint_prompt(ctx)
    # 这些在 System Prompt 里已经写过，user 里不该再来一遍
    assert "严格静动态分离" not in prompt
    assert "杜绝千人一面" not in prompt
    assert "只输出一个合法 JSON" not in prompt
    # user 只补 System 没给的上下文：平台节奏、体量、作者补充、硬约束。
    assert "首发平台" in prompt
    assert "全书体量" in prompt
    assert "补充设定与硬性约束" in prompt


@pytest.mark.parametrize("node", ["director", "reviewer"])
def test_inline_context_has_no_json_braces(node):
    """行内位置用 `k=v` 而不是 `{"k": "v"}`：同样的信息，少一半语法噪声。"""
    from scripts.prompt_budget import collect

    row = collect()[node]
    head = row["user_head"]
    assert '{"' not in head
