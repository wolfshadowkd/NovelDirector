"""Narrative Architecture：生成、规整、自检、确认与建书（Stage 7）。

这一组钉的是五件事：

1. **形状与设计文档 §5 一致**。顶层 12 个字段 + 服务端 `metadata`。
2. **local_key 唯一且引用完整**（工程约束一）。重号要改名并报出来，
   `depends_on` / `related_threads` / `threads` / `dependencies` 必须落在真实 key 上，
   因果链不许成环。
3. **character_ref 必须落到 Bible / Opening Conditions 的人物上**（工程约束二）。
   落不到就报出可用 id 清单——只说「无效」等于让作者自己猜。
4. **status 与 source 是两件事**。`unknown` 带正文、`confirmed` 没有 source
   都要报：前者会让下游把「没定」当成一条设计，后者是把 AI 推断冒充成事实。
5. **确认后不可被草案覆盖**。下游 Planning 已经照着它写了细纲。

另外钉住「模型退化形状」：`{"thread_rescue": {...}}` 形式的对象、裸字符串、
`[{"type":"text","text":"..."}]` 信封、以及被硬截断的 JSON。

主夹具用的是设计文档 §4 里那份真实生成的 v1.0（末世 / 手表 / 好友牺牲），
因为「真实输出无自检问题」比任何构造用例都更能说明这套检查不过敏。
"""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import text

from app.core.errors import HardValidationFailed
from app.services import architecture as service
from app.services.model_gateway import GatewayResponse

IDEA = "末世里好友为救主角牺牲，主角靠一块手表反复回溯试图救他"

#: 设计文档 §5 的顶层字段 + 服务端 metadata，一个不多一个不少。
SCHEMA_KEYS = {
    "schema_version",
    "stage",
    "design_status",
    "metadata",
    "story_spine",
    "narrative_threads",
    "thread_interactions",
    "mystery_architecture",
    "character_architecture",
    "dramatic_progression",
    "ending_requirements",
    "unresolved_decisions",
    "architecture_validation",
    # v2.1 现代字段
    "character_arcs",
    "story_arcs",
    "world_escalation_clock",
    "mystery_and_foreshadow_blueprint",
}


# ---------------------------------------------------------------------------
# 夹具：设计文档 §4 的真实输出
# ---------------------------------------------------------------------------
def _document(**overrides) -> dict:
    document = {
        "schema_version": "1.0",
        "stage": "narrative_architecture",
        "design_status": "proposed",
        "story_spine": {
            "central_dramatic_question": {
                "content": "主角能否在反复尝试拯救好友、逐步揭开末世真相的过程中，找到改变好友死亡结果的方法？",
                "status": "proposed",
                "source": "ai_inferred",
            },
            "core_causal_chain": [
                {
                    "local_key": "spine_01",
                    "content": "末世里用以物换物的日常伦理维持秩序：交换是明面上的契约，一个人能不能「被算成物」取决于谁先抬头看账本。",
                    "causal_role": "开局规则",
                    "depends_on": [],
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "local_key": "spine_02",
                    "content": "危险来临时牺牲可以被「记账」：救人不算事实，只有被写进账本的牺牲才会被接续承认。",
                    "causal_role": "杠杆一",
                    "depends_on": ["spine_01"],
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "local_key": "spine_03",
                    "content": "一块旧表在手里可以反复拨回几分钟：每次拨回都折旧一次它的外壳，能换到的是重来一次，不是回到更早。",
                    "causal_role": "杠杆二",
                    "depends_on": ["spine_02"],
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "local_key": "spine_04",
                    "content": "反复拨表会磨损拨回能力本身：同一个窗口内能重来几次有上限，越用越钝。",
                    "causal_role": "代价",
                    "depends_on": ["spine_03"],
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "local_key": "spine_05",
                    "content": "账本与真相之间存在对不上的条目：追查这些条目就能拆掉一条已成立的解释层级。",
                    "causal_role": "反制层级",
                    "depends_on": ["spine_04"],
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "local_key": "spine_06",
                    "content": "一旦看穿记账的人是谁，就能反过来在账本里写下对自己有利的一条——这是从被记账到记账者的唯一通道。",
                    "causal_role": "收束杠杆",
                    "depends_on": ["spine_05"],
                    "status": "proposed",
                    "source": "derived",
                },
            ],
            "progression_logic": {
                "content": "以拯救好友作为直接驱动力，以调查末世真相作为信息推进机制，两条主线交替推进。",
                "status": "proposed",
                "source": "derived",
            },
        },
        "narrative_threads": [
            {
                "local_key": "thread_rescue",
                "name": "好友拯救线",
                "thread_type": "main",
                "dramatic_goal": "改变好友反复死亡的结果。",
                "driving_force": "主角拯救好友的持续动机，以及现阶段无法改变死亡的困境。",
                "progression_pattern": "通过不同阶段的救援尝试推进，每次尝试必须产生新的行动结果或策略调整。",
                "completion_condition": "明确好友最终是否获救，并完整回应反复死亡的原因。",
                "related_threads": ["thread_truth"],
                "status": "confirmed",
                "source": "user_input",
            },
            {
                "local_key": "thread_truth",
                "name": "末世真相调查线",
                "thread_type": "main",
                "dramatic_goal": "逐步揭示末世成因及其与时间回溯、好友死亡的关联。",
                "driving_force": "反复回溯过程中出现的异常与未能解释的现象。",
                "progression_pattern": "线索积累、假设形成、局部验证与认知修正。",
                "completion_condition": "对末世真相及其与时间回溯、好友死亡的因果关系给出完整解释。",
                "related_threads": ["thread_rescue"],
                "status": "confirmed",
                "source": "user_input",
            },
        ],
        "thread_interactions": [
            {
                "local_key": "interaction_01",
                "threads": ["thread_rescue", "thread_truth"],
                "interaction_type": "information",
                "description": "救援尝试为调查提供线索；调查获得的新认知又影响后续救援策略。",
                "dramatic_effect": "两条主线相互提供推进动力。",
                "status": "proposed",
                "source": "ai_inferred",
            },
            {
                "local_key": "interaction_02",
                "threads": ["thread_rescue", "thread_truth"],
                "interaction_type": "cause",
                "description": "好友反复死亡、时间回溯与末世真相存在共同的因果关联，具体机制尚未确定。",
                "dramatic_effect": "把两个目标汇聚到同一个核心谜题网络上。",
                "status": "confirmed",
                "source": "user_input",
            },
        ],
        "mystery_architecture": {
            "core_mystery": "好友为什么在反复回溯后仍然死亡？时间回溯与末世真相是什么关系？",
            "mysteries": [
                {
                    "local_key": "mystery_friend_death",
                    "question": "为什么主角多次回溯并尝试救援，好友仍然死亡？",
                    "known_facts": ["好友为救主角而牺牲。", "主角获得回溯能力后多次尝试救援。"],
                    "unknowns": ["好友死亡的客观原因。", "救援失败的具体机制。"],
                    "dependencies": ["mystery_watch", "mystery_apocalypse"],
                    "initial_anomaly": "好友的尸体在同一个位置出现第二次，伤口却与第一次不同。",
                    "final_answer_required": True,
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "local_key": "mystery_watch",
                    "question": "手表为什么拥有时间回溯能力？它的来源、机制和意义是什么？",
                    "known_facts": ["主角在逃亡途中获得手表。", "手表具有时间回溯能力。"],
                    "unknowns": ["手表的来源。", "回溯的触发条件、范围和代价。"],
                    "dependencies": ["mystery_friend_death", "mystery_apocalypse"],
                    "initial_anomaly": "表盘背面刻着一行被指甲反复刮过的旧字，但数字已经看不清。",
                    "final_answer_required": True,
                    "status": "proposed",
                    "source": "ai_inferred",
                },
                {
                    "local_key": "mystery_apocalypse",
                    "question": "末世为什么发生？末世成因与时间回溯、好友死亡之间有什么关系？",
                    "known_facts": ["故事发生在已经出现的末世环境中。"],
                    "unknowns": ["末世的客观成因。", "末世与手表之间的具体关系。"],
                    "dependencies": ["mystery_friend_death", "mystery_watch"],
                    "initial_anomaly": "城里每块告示牌上的生效日期都写着同一天。",
                    "final_answer_required": True,
                    "status": "confirmed",
                    "source": "user_input",
                },
            ],
            "information_policy": {
                "description": "控制主角与读者获得信息的时间差，客观真相、人物认知和读者认知分别管理。",
                "constraints": [
                    "不得提前揭示尚未确定的核心因果机制。",
                    "线索、猜测、局部解释和客观真相必须明确区分。",
                ],
                "status": "proposed",
                "source": "ai_inferred",
            },
        },
        "character_architecture": [
            {
                "character_ref": "protagonist",
                "narrative_role": "主要行动者、救援线驱动者和真相调查者。",
                "dramatic_goal": "拯救牺牲的好友，并通过反复回溯理解末世真相。",
                "internal_conflict": None,
                "development_direction": "从依赖回溯能力直接救援，转向理解事件背后的因果关系。",
                "relationship_dynamics": ["与好友的关系是救援动机和情感主线的核心。"],
                "story_function": ["推动救援主线。", "推动真相调查。", "连接三个核心谜题。"],
                "status": "proposed",
                "source": "ai_inferred",
            },
            {
                "character_ref": "friend",
                "narrative_role": "核心情感人物、救援目标和死亡谜题的中心人物。",
                "dramatic_goal": None,
                "internal_conflict": None,
                "development_direction": "尚未确定，需要在 Core Bible 阶段补充人物背景与独立动机。",
                "relationship_dynamics": ["与主角存在好友关系。", "为救主角而牺牲。"],
                "story_function": ["建立核心情感牵引。", "触发救援主线。"],
                "status": "proposed",
                "source": "derived",
            },
        ],
        "dramatic_progression": {
            "escalation_logic": "通过救援结果持续无法改变、真相逐渐显现以及主角不断修正认知来升级冲突。",
            "progression_dimensions": [
                {
                    "dimension": "救援压力",
                    "progression": "从直接尝试改变死亡结果，发展到必须先理解死亡原因。",
                    "status": "proposed",
                    "source": "ai_inferred",
                },
                {
                    "dimension": "认知进展",
                    "progression": "从认识回溯能力，到发现重复异常，再到理解三个谜题的关联。",
                    "status": "proposed",
                    "source": "ai_inferred",
                },
            ],
            "payoff_strategy": [
                {
                    "local_key": "payoff_rescue",
                    "payoff": "好友死亡问题得到最终回应，明确主角是否成功改变死亡结果。",
                    "required_setup": ["多次救援尝试及其结果。", "好友死亡与其他谜题的关联。"],
                    "emotional_effect": "形成围绕友情、牺牲、希望与最终选择的情感回报。",
                    "status": "proposed",
                    "source": "derived",
                },
                {
                    "local_key": "payoff_apocalypse",
                    "payoff": "揭示末世真相及其与好友死亡、时间回溯之间的关系。",
                    "required_setup": ["末世异常线索。", "能够相互印证的因果证据。"],
                    "emotional_effect": "形成悬疑解答和认知反转的回报。",
                    "status": "proposed",
                    "source": "derived",
                },
            ],
            "repetition_control": "每次回溯必须在行动策略、信息认知、冲突条件或人物关系中至少一项产生有效变化。",
        },
        "ending_requirements": {
            "required_resolutions": [
                {
                    "question": "好友为什么会在反复回溯后仍然死亡？",
                    "resolution_requirement": "必须解释好友死亡的真实原因，以及现阶段无法改变结果的原因。",
                    "status": "confirmed",
                    "source": "derived",
                },
                {
                    "question": "主角最终能否改变好友死亡的结果？",
                    "resolution_requirement": "必须给出明确结果及因果解释，不能把现阶段无法改变等同于永久不可改变。",
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "question": "末世真相是什么？",
                    "resolution_requirement": "必须对末世成因和关键过程给出足以解释核心剧情的回应。",
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "question": "时间回溯、手表、好友死亡和末世真相之间有什么关系？",
                    "resolution_requirement": "必须形成一致、无关键矛盾的因果解释。",
                    "status": "confirmed",
                    "source": "user_input",
                },
            ],
            "outcome_boundaries": [
                {
                    "description": "不得将好友在现阶段无法获救解释为客观上永远无法改变死亡结果。",
                    "boundary_type": "prohibited",
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "description": "拯救好友与调查真相作为默认双主线，由用户选择先推哪一条。",
                    "boundary_type": "default",
                    "overridable_by_user": True,
                    "status": "confirmed",
                    "source": "user_input",
                },
                {
                    "description": "好友最终是否获救、主角是否付出代价均未确定。",
                    "boundary_type": "undecided",
                    "status": "unknown",
                    "source": "derived",
                },
            ],
            "ending_direction": {"content": None, "status": "unknown", "source": "derived"},
        },
        "unresolved_decisions": [
            {
                "question": "时间回溯的基本机制、触发条件、范围和限制是什么？",
                "impact": "影响手表设定、救援逻辑、重复控制和后续规划。",
                "decision_priority": "high",
            },
            {
                "question": "好友的独立人物目标、性格和与主角的关系基础是什么？",
                "impact": "影响人物可信度与情感回报。",
                "decision_priority": "high",
            },
            {
                "question": "故事最终希望采用怎样的结局取向？",
                "impact": "影响故事骨架、回报设计和最终解决方案。",
                "decision_priority": "medium",
            },
        ],
        "architecture_validation": {
            "contract_compliance": "pass",
            "causal_coherence": "warning",
            "thread_coherence": "pass",
            "mystery_coherence": "warning",
            "missing_dependencies": ["手表时间回溯机制的基础规则。"],
            "issues": [
                "当前因果链能够表达已知事件，但不能确定反复死亡的具体机制。",
                "谜题揭露层级目前是结构性建议，不代表已经确定的剧情事实。",
            ],
        },
    }
    document.update(overrides)
    return document


def _bible() -> dict:
    return {"characters": [{"character_id": "protagonist"}, {"character_id": "friend"}]}


def _opening() -> dict:
    return {
        "opening_conditions_version": "0.1",
        "character_states": [
            {"character_id": "protagonist", "existence": {"value": "存活"}},
            {"character_id": "friend", "existence": {"value": "存活"}},
        ],
    }


def _confirmed(**overrides) -> dict:
    document = _document(**overrides)
    document["design_status"] = "confirmed"
    return document


def _issues(document: dict, **kwargs) -> list[str]:
    kwargs.setdefault("bible", _bible())
    kwargs.setdefault("opening", _opening())
    return [item["issue"] for item in service.architecture_problems(document, **kwargs)]


# ---------------------------------------------------------------------------
# 形状与服务端职责
# ---------------------------------------------------------------------------
def test_top_level_keys_match_the_prompt_schema():
    model, _ = service.validate_document(_document())
    assert set(model.model_dump(mode="json")) == SCHEMA_KEYS


def test_prompt_template_covers_every_top_level_key():
    """提示语里的模板必须描述所有要求的结构，而且只描述这些。"""
    prompt = service.ARCHITECTURE_SYSTEM_PROMPT
    for key in service.MODEL_OUTPUT_FIELDS:
        assert f'"{key}"' in prompt, key
    # 落库形状里的服务端字段与 v2.0 兼容字段不该出现在模型输出清单里。
    for legacy in (
        "schema_version",
        "stage",
        "design_status",
        "mystery_architecture",
        "character_architecture",
        "dramatic_progression",
        "architecture_validation",
    ):
        assert legacy not in service.MODEL_OUTPUT_FIELDS, legacy


def test_retry_directive_matches_the_system_prompt_fields():
    """重试提示词只能要求 System Prompt 里已有的字段。

    2026-12-10 的回归：重试清单取自 `ArchitectureDocument.model_fields`，
    多出 7 个模型从没被要求写的字段，遵守 System Prompt 的输出被整段作废重跑。
    """
    directive = service._retry_json_directive()
    for key in service.MODEL_OUTPUT_FIELDS:
        assert key in directive, key
    for legacy in (
        "schema_version",
        "stage",
        "design_status",
        "mystery_architecture",
        "character_architecture",
        "dramatic_progression",
        "architecture_validation",
    ):
        assert not re.search(rf"(?<![a-z_]){legacy}(?![a-z_])", directive), legacy
    assert "10 个字段" in directive


def test_retry_directive_is_included_in_the_generation_attempts():
    """重试指令必须真的接在第二次调用后面（不能只是写了个函数）。"""
    assert "_retry_json_directive" in service.compile_architecture.__code__.co_names


def test_strict_schema_closes_every_object():
    """设计文档 §2 的实现注意点：模板不是严格 Schema，导出的这份才是。

    严格 Structured Outputs 要求每个 object 都 `additionalProperties: false`
    且全字段必填，否则模型可以少字段、多字段而接口照样返回 200。
    """
    schema = service.strict_json_schema()

    def walk(node, path="$"):
        if isinstance(node, dict):
            # 只检查有固定字段的对象；`dict[str, str]` 的 additionalProperties
            # 是一份子 Schema，不是布尔值。
            if isinstance(node.get("properties"), dict):
                assert node.get("additionalProperties") is False, path
                assert set(node.get("required") or []) == set(node["properties"]), path
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    walk(schema)


def test_metadata_is_filled_by_the_server():
    """`story_id` 不能由模型生成：它写的是 `story_001` 这类示例值。"""
    document, _ = service.normalize_architecture(
        _document(metadata={"story_id": "story_001", "source_versions": {}})
    )
    service.fill_metadata(
        document, project_id="9f1c-project", source_versions={"genesis": "1.0"}
    )
    assert document["metadata"]["story_id"] == "9f1c-project"
    assert document["metadata"]["source_versions"]["genesis"] == "1.0"
    assert document["design_status"] == "proposed"


def test_model_self_confirmed_is_downgraded():
    """确认是作者的动作，模型写 `confirmed` 一律降回 proposed。"""
    document, _ = service.normalize_architecture(_document(design_status="confirmed"))
    document, problems = service.strip_self_confirmed(document)
    assert document["design_status"] == "proposed"
    assert any("确认是作者的动作" in item["issue"] for item in problems)


def test_local_keys_are_generated_when_missing():
    raw = _document()
    for step in raw["story_spine"]["core_causal_chain"]:
        step.pop("local_key", None)
    model, _ = service.validate_document(raw)
    keys = [step.local_key for step in model.story_spine.core_causal_chain]
    assert keys == [f"spine_{index:02d}" for index in range(1, 7)]


def test_duplicate_local_keys_are_renamed_and_reported():
    """两个 `thread_main` 会让「哪条线依赖哪条线」永久说不清。"""
    raw = _document()
    for thread in raw["narrative_threads"]:
        thread["local_key"] = "thread_main"
    model, problems = service.validate_document(raw)
    keys = [thread.local_key for thread in model.narrative_threads]
    assert keys == ["thread_main", "thread_main_2"]
    assert any("重复出现" in item["issue"] for item in problems)


def test_threads_compressed_as_object_are_expanded():
    """模型会把数组压成 `{local_key: {...}}`。认不出的话主线会整块消失。"""
    raw = _document()
    threads = {item["local_key"]: item for item in raw["narrative_threads"]}
    for item in threads.values():
        item.pop("local_key")
    raw["narrative_threads"] = threads
    model, _ = service.validate_document(raw)
    assert [item.local_key for item in model.narrative_threads] == [
        "thread_rescue",
        "thread_truth",
    ]


def test_interaction_with_one_thread_is_dropped():
    raw = _document()
    raw["thread_interactions"] = [
        {"threads": ["thread_rescue"], "description": "单线不算交互"}
    ]
    model, _ = service.validate_document(raw)
    assert model.thread_interactions == []


# ---------------------------------------------------------------------------
# 自检：引用完整、人物落地、状态自洽
# ---------------------------------------------------------------------------
def test_clean_document_has_no_problems():
    """设计文档 §4 的真实输出应当零问题——检查过敏比漏检更糟。"""
    assert _issues(_document()) == []


def test_dangling_dependency_is_reported():
    raw = _document()
    raw["story_spine"]["core_causal_chain"][2]["depends_on"] = ["spine_99"]
    assert any("不在因果链里" in issue for issue in _issues(raw))


def test_spine_written_as_scripted_beat_is_reported():
    """因果链写成「谁在第几章抓住了什么」，等于替读者赢了这一场。"""
    raw = _document()
    raw["story_spine"]["core_causal_chain"][0]["content"] = (
        "主角抓住告示牌上两个词的区别，把自己从「未登记者即货品」里摘出来，守卫记进上报。"
    )
    issues = _issues(raw)
    assert any("写成了具体情节" in issue for issue in issues)


def test_spine_leverage_phrasing_is_not_flagged():
    """只写规则与另一种读法不算写情节——这是新 schema 想要的写法。"""
    raw = _document()
    raw["story_spine"]["core_causal_chain"][0]["content"] = (
        "告示牌上的两条规则把同一个东西拆成两套说法，套用时可以选对自己有利的那一套。"
    )
    assert not any("写成了具体情节" in issue for issue in _issues(raw))


def test_required_ending_boundary_conflicts_with_user_ownership():
    """契约说终局由用户决定，架构再写 required 就是上游自相矛盾。"""
    raw = _document()
    raw["ending_requirements"]["outcome_boundaries"][0] = {
        "description": "主角必须留在雾里当修订者。",
        "boundary_type": "required",
        "status": "confirmed",
        "source": "user_input",
    }
    contract = {
        "rules": [
            {
                "statement": "规则层级跃迁的时点与终局走向由用户决定。",
                "severity": "blocking",
            }
        ]
    }
    issues = _issues(raw, contract=contract)
    assert any("终局由用户决定" in issue for issue in issues)
    # 没有契约时同一份文档不该被这条检查误伤。
    assert not any("终局由用户决定" in issue for issue in _issues(raw))


def test_default_boundary_must_stay_overridable():
    raw = _document()
    raw["ending_requirements"]["outcome_boundaries"].append(
        {
            "description": "默认结局是主角逃回现实。",
            "boundary_type": "default",
            "overridable_by_user": False,
            "status": "proposed",
            "source": "ai_inferred",
        }
    )
    assert any("不可推翻" in issue for issue in _issues(raw))


def test_multiple_current_arcs_are_reported():
    raw = _document()
    raw["story_arcs"] = [
        {"arc_id": "arc_01", "order_hint": 1, "current": True, "arc_goal": "x", "central_tension": "y"},
        {"arc_id": "arc_02", "order_hint": 2, "current": True, "arc_goal": "x", "central_tension": "y"},
    ]
    issues = _issues(raw)
    assert any("同时标成当前幕" in issue for issue in issues)


def test_story_arcs_pick_a_single_current_by_order_hint():
    """模型没标 current 时服务端派生唯一的当前幕，不让导演台没幕可用。"""
    raw = _document()
    raw["story_arcs"] = [
        {"arc_id": "arc_02", "order_hint": 2, "arc_goal": "x", "central_tension": "y"},
        {"arc_id": "arc_01", "order_hint": 1, "arc_goal": "z", "central_tension": "w"},
    ]
    normalized, _ = service.normalize_architecture(raw)
    arcs = normalized["story_arcs"]
    assert [arc["arc_id"] for arc in arcs] == ["arc_01", "arc_02"]
    assert [arc["current"] for arc in arcs] == [True, False]


def test_escalation_tiers_must_not_carry_a_chapter_budget():
    """非当前幕的 soft_span 一律剥掉：否则各幕章数相加又成了全书预算。"""
    raw = _document()
    raw["story_arcs"] = [
        {
            "arc_id": "arc_01",
            "order_hint": 1,
            "arc_goal": "当前局面",
            "central_tension": "张力",
            "soft_span": {"min_chapters": 5, "max_chapters": 12},
        },
        {
            "arc_id": "arc_02",
            "order_hint": 2,
            "arc_goal": "升级层级",
            "central_tension": "张力",
            "soft_span": {"min_chapters": 6, "max_chapters": 20},
        },
        {
            "arc_id": "arc_03",
            "order_hint": 3,
            "arc_goal": "再升级",
            "central_tension": "张力",
            "soft_span": {"min_chapters": 8, "max_chapters": 30},
        },
    ]
    normalized, problems = service.normalize_architecture(raw)
    arcs = normalized["story_arcs"]
    assert arcs[0]["soft_span"] == {"min_chapters": 5, "max_chapters": 12}
    assert arcs[1]["soft_span"] == {}
    assert arcs[2]["soft_span"] == {}
    assert any("升级层级不该带 soft_span" in item["issue"] for item in problems)


def test_too_many_story_arcs_is_reported():
    """当前幕 + 至多 4 条升级层级；第 6 条起就是在预写全书分幕。"""
    raw = _document()
    raw["story_arcs"] = [
        {
            "arc_id": f"arc_{index:02d}",
            "order_hint": index,
            "arc_goal": "局面",
            "central_tension": "张力",
        }
        for index in range(1, 7)
    ]
    issues = _issues(raw)
    assert any("升级层级最多" in issue for issue in issues)


def test_foreshadow_blueprint_drops_arc_coordinates():
    """伏笔不许在开局就钉死「第几幕埋、第几幕收」。"""
    raw = _document()
    raw["mystery_and_foreshadow_blueprint"] = {
        "foreshadow_blueprints": [
            {
                "foreshadow_id": "f1",
                "summary": "红笔上的牙印。",
                "target_plant_arc_id": "arc_02",
                "target_close_stage": "mid",
                "status": "planted",
            }
        ]
    }
    normalized, _ = service.normalize_architecture(raw)
    item = normalized["mystery_and_foreshadow_blueprint"]["foreshadow_blueprints"][0]
    assert "target_plant_arc_id" not in item
    assert "target_close_stage" not in item
    assert item["status"] == "planted"
    assert item["potential_targets"] == []


def _blueprint(raw_mysteries: list[dict]) -> dict:
    document = _document()
    document["mystery_and_foreshadow_blueprint"] = {
        "core_mystery": "账本上到底是谁在记。",
        "mysteries": raw_mysteries,
        "foreshadow_blueprints": [],
        "information_policy": "只给异常，不给解释。",
    }
    return document


def test_blueprint_mystery_keeps_mystery_id():
    """蓝图里的谜题主键叫 `mystery_id`，规范化不许把它丢掉。

    2026-12-10 线上 500：`_mystery()` 只输出 `local_key`，而
    `MysteryBlueprintV2.mystery_id` 是必填——生成跑完 200 秒，响应模型
    校验直接抛 ValidationError。
    """
    document = _blueprint(
        [
            {
                "mystery_id": "mys_01",
                "question": "丙七念到一半为什么停住？",
                "initial_anomaly": "登记簿上那半句被划掉了。",
            }
        ]
    )
    normalized, _ = service.normalize_architecture(document)
    item = normalized["mystery_and_foreshadow_blueprint"]["mysteries"][0]
    assert item["mystery_id"] == "mys_01"
    # 两处引用同一批谜题，两个 key 必须一致，否则引用指向不存在的东西。
    assert item["local_key"] == item["mystery_id"]


def test_blueprint_mystery_without_id_gets_one():
    """模型漏写 key 时补一个，而不是留空字符串让下游无从引用。"""
    document = _blueprint([{"question": "那半句是什么？"}])
    normalized, _ = service.normalize_architecture(document)
    service.assign_local_keys(normalized)
    item = normalized["mystery_and_foreshadow_blueprint"]["mysteries"][0]
    assert item["mystery_id"] == "mystery_01"
    assert item["local_key"] == "mystery_01"


def test_blueprint_mystery_ids_are_deduped():
    """重号要改名并报出来——两条谜题共用一个 id，引用就分不清指哪条。"""
    document = _blueprint(
        [
            {"mystery_id": "mys_01", "question": "第一问？"},
            {"mystery_id": "mys_01", "question": "第二问？"},
        ]
    )
    normalized, _ = service.normalize_architecture(document)
    problems = service.assign_local_keys(normalized)
    items = normalized["mystery_and_foreshadow_blueprint"]["mysteries"]
    assert [item["mystery_id"] for item in items] == ["mys_01", "mys_01_2"]
    assert all(item["local_key"] == item["mystery_id"] for item in items)
    assert any(
        problem["field"] == "mystery_and_foreshadow_blueprint.mysteries.mystery_id"
        for problem in problems
    )


def test_normalized_document_passes_response_model():
    """生成结果必须能过响应模型——这是这次 500 的直接复现点。"""
    from app.schemas.architecture import ArchitectureDocument

    document = _blueprint(
        [
            {
                "mystery_id": "mys_01",
                "question": "丙七念到一半为什么停住？",
                "dependencies": [],
                "initial_anomaly": "登记簿上那半句被划掉了。",
                "final_answer_required": True,
            }
        ]
    )
    normalized, _ = service.normalize_architecture(document)
    service.assign_local_keys(normalized)
    service.fill_metadata(normalized, project_id="p1")
    model = ArchitectureDocument.model_validate(normalized)
    assert model.mystery_and_foreshadow_blueprint.mysteries[0].mystery_id == "mys_01"


def test_causal_cycle_is_reported():
    raw = _document()
    raw["story_spine"]["core_causal_chain"][0]["depends_on"] = ["spine_06"]
    issues = _issues(raw)
    assert any("成环" in issue for issue in issues)


def test_related_thread_must_exist():
    raw = _document()
    raw["narrative_threads"][0]["related_threads"] = ["thread_ghost"]
    assert any("不是已定义的叙事线" in issue for issue in _issues(raw))


def test_interaction_thread_must_exist():
    raw = _document()
    raw["thread_interactions"][0]["threads"] = ["thread_rescue", "thread_ghost"]
    assert any("未定义的叙事线" in issue for issue in _issues(raw))


def test_mystery_dependency_must_exist():
    raw = _document()
    raw["mystery_architecture"]["mysteries"][0]["dependencies"] = ["mystery_ghost"]
    assert any("不在 mysteries 里" in issue for issue in _issues(raw))


def test_mystery_dependency_thread_id_sanitized_and_diagnosed():
    raw = _document()
    # 模拟模型误将叙事线 ID 填入 dependencies
    raw["mystery_architecture"]["mysteries"][0]["dependencies"] = ["thread_rescue", "t2"]
    # 1. 规整层应自动剔除已知的叙事线 ID，自愈为安全列表
    normalized, _ = service.normalize_architecture(raw)
    cleaned_deps = normalized["mystery_architecture"]["mysteries"][0]["dependencies"]
    assert "thread_rescue" not in cleaned_deps

    # 2. 若直接通过 architecture_problems 检查包含叙事线 ID 的原始字典，应精确报出“是叙事线而非前置谜题”
    problems = service.architecture_problems(raw)
    assert any("是叙事线（thread_id）而非前置谜题" in p.get("issue", "") for p in problems)


def test_character_ref_must_map_to_a_real_character():
    """工程约束二：`char_chenmo` 这种名字落不到 Bible 上，功能就悬空了。"""
    raw = _document()
    raw["character_architecture"][0]["character_ref"] = "char_chenmo"
    issues = _issues(raw)
    assert any("映射不到" in issue for issue in issues)
    # 报错要给出可用 id，否则作者只能猜。
    assert any("protagonist" in issue for issue in issues)


def test_bible_character_without_narrative_function_is_reported():
    raw = _document()
    raw["character_architecture"] = [
        item for item in raw["character_architecture"] if item["character_ref"] != "friend"
    ]
    assert any("没有叙事功能" in issue for issue in _issues(raw))


def test_character_ref_written_as_name_still_covers_the_bible_character():
    """实测模型会把 `character_ref` 写成人物姓名。

    那不是错，只是没对齐键名——但覆盖检查必须按正式 id 算，否则
    「架构里明明写了 friend，只是写成林岸」会被误报成「friend 没有叙事功能」。
    """
    raw = _document()
    raw["character_architecture"][1]["character_ref"] = "林岸"
    bible = {
        "characters": [
            {"character_id": "protagonist"},
            {"character_id": "friend", "identity": {"value": "林岸"}},
        ]
    }
    issues = _issues(raw, bible=bible)
    assert not any("映射不到" in issue for issue in issues)
    assert not any("没有叙事功能" in issue for issue in issues)


def test_unknown_item_with_content_is_reported():
    raw = _document()
    raw["ending_requirements"]["ending_direction"] = {
        "content": "主角最终牺牲自己",
        "status": "unknown",
        "source": "derived",
    }
    assert any("unknown 却带着正文" in issue for issue in _issues(raw))


def test_confirmed_item_without_source_is_reported():
    """标成已确认却不说谁说的，等于把 AI 推断冒充成作者的决定。"""
    raw = _document()
    raw["story_spine"]["central_dramatic_question"]["status"] = "confirmed"
    raw["story_spine"]["central_dramatic_question"]["source"] = None
    assert any("没有 source" in issue for issue in _issues(raw))


def test_chapter_scope_is_reported():
    """§二.8：卷数、章节数、场景和 Beat 属于 Planning。"""
    raw = _document()
    raw["dramatic_progression"]["repetition_control"] = "第三章必须揭晓第一个谜底"
    assert any("卷章划分" in issue for issue in _issues(raw))


def test_beat_scope_is_reported():
    raw = _document()
    raw["narrative_threads"][0]["progression_pattern"] = "每章 3 个 Beat 交替推进"
    assert any("Beat" in issue for issue in _issues(raw))


def test_mystery_requiring_an_answer_needs_a_resolution():
    """埋了不填就是烂尾。"""
    raw = _document()
    raw["ending_requirements"]["required_resolutions"] = [
        item
        for item in raw["ending_requirements"]["required_resolutions"]
        if "末世" not in item["question"]
    ]
    issues = _issues(raw)
    assert any("埋了不填" in issue for issue in issues) or any(
        "数量上就答不完" in issue for issue in issues
    )


def test_prohibited_boundary_conflicting_with_payoff_is_reported():
    raw = _document()
    raw["dramatic_progression"]["payoff_strategy"][0]["payoff"] = (
        "好友在现阶段无法获救，且永远无法改变死亡结果。"
    )
    issues = _issues(raw)
    assert any("prohibited 结局边界冲突" in issue for issue in issues)


def test_contract_forbidden_statement_conflicting_with_payoff_is_reported():
    contract = {
        "rules": [
            {
                "rule_type": "hard",
                "severity": "blocking",
                "statement": "不得让主角在没有任何代价的情况下改变死亡结果。",
            }
        ]
    }
    raw = _document()
    raw["dramatic_progression"]["payoff_strategy"][0]["payoff"] = (
        "主角在没有任何代价的情况下改变死亡结果。"
    )
    issues = _issues(raw, contract=contract)
    assert any("契约里的硬约束" in issue for issue in issues)


def test_validation_warning_without_issues_is_reported():
    raw = _document()
    raw["architecture_validation"]["issues"] = []
    assert any("却没给任何 issue" in issue for issue in _issues(raw))


def test_missing_dependency_without_open_decision_is_reported():
    raw = _document()
    raw["unresolved_decisions"] = []
    assert any("不知道该问作者什么" in issue for issue in _issues(raw))


def test_thread_without_goal_is_reported():
    raw = _document()
    raw["narrative_threads"][1]["dramatic_goal"] = None
    assert any("没有戏剧目标" in issue for issue in _issues(raw))


def test_main_thread_without_completion_condition_is_reported():
    raw = _document()
    raw["narrative_threads"][0]["completion_condition"] = None
    assert any("没有完成条件" in issue for issue in _issues(raw))


def test_no_interaction_between_two_threads_is_reported():
    raw = _document()
    raw["thread_interactions"] = []
    assert any("没有任何交互" in issue for issue in _issues(raw))


# ---------------------------------------------------------------------------
# 模型退化形状
# ---------------------------------------------------------------------------
def test_salvage_truncated_json_keeps_complete_members():
    raw = json.dumps(_document(), ensure_ascii=False)
    cut = raw[: raw.index('"ending_requirements"')]
    repaired = service._salvage_truncated(cut)
    assert repaired is not None
    payload = json.loads(repaired)
    assert "story_spine" in payload


def test_envelope_is_unwrapped():
    raw = {"type": "text", "text": json.dumps(_document(), ensure_ascii=False)}
    payload = service._coerce_payload([raw])
    assert payload is not None
    assert "narrative_threads" in payload


def test_raw_newline_inside_a_string_does_not_discard_the_whole_output():
    """裸换行落进字符串时补一个引号，而不是把整份架构作废。

    2026-12-10 的真实输出：两万多字的 JSON 里只有
    `"decision_priority": "high` 后面直接换行，`json.loads` 整段失败，
    一次 132 秒的生成被丢掉重跑。
    """
    broken = (
        '{"narrative_threads": [{"name": "主线"}], '
        '"unresolved_decisions": [{"question": "结局？", '
        '"impact": "决定落点", "decision_priority": "high\n    }]}'
    )
    with pytest.raises(json.JSONDecodeError):
        json.loads(broken)
    payload = service._coerce_payload(broken)
    assert payload is not None
    assert payload["unresolved_decisions"][0]["decision_priority"] == "high"


def test_string_items_do_not_crash_normalisation():
    raw = _document()
    raw["dramatic_progression"]["payoff_strategy"] = ["好友获救或明确无法获救"]
    raw["ending_requirements"]["outcome_boundaries"] = ["结局取向未定"]
    model, _ = service.validate_document(raw)
    assert model.dramatic_progression.payoff_strategy[0].payoff == "好友获救或明确无法获救"
    assert model.ending_requirements.outcome_boundaries[0].boundary_type == "undecided"


# ---------------------------------------------------------------------------
# 落库与确认
# ---------------------------------------------------------------------------
def test_empty_view_is_a_supported_state():
    """架构不存在（新书立项期 / 旧数据已清空）时返回空视图，不报错。

    `GET /architecture` 对 `document=null` 的处理是设计内状态：面板要能说
    「还没生成」，而不是把作者挡在一个 500 前面。
    """
    view = service.build_view(None)
    assert view.document is None
    assert view.confirmed is False
    assert view.problems == []


def test_enforce_confirmed_rejects_a_draft():
    with pytest.raises(HardValidationFailed):
        service.enforce_confirmed(_document())


def test_enforce_confirmed_accepts_a_confirmed_document():
    assert service.enforce_confirmed(_confirmed()).design_status == "confirmed"


async def _draft(client) -> str:
    res = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": IDEA, "step": 7, "drafts": {}},
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


@pytest.mark.asyncio
async def test_write_architecture_refuses_to_overwrite_a_confirmed_one(
    client, session_factory
):
    draft_id = await _draft(client)
    async with session_factory() as session:
        await service.write_architecture(session, draft_id, _confirmed())
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed):
            await service.write_architecture(session, draft_id, _document())


@pytest.mark.asyncio
async def test_confirm_sets_confirmed_at_and_is_idempotent(client, session_factory):
    draft_id = await _draft(client)
    async with session_factory() as session:
        await service.write_architecture(session, draft_id, _document())
        await session.commit()

    async with session_factory() as session:
        first = await service.confirm_architecture(session, draft_id, bible=_bible())
        await session.commit()
        assert first["document"]["design_status"] == "confirmed"
        assert first["document"]["metadata"]["confirmed_at"]

        second = await service.confirm_architecture(session, draft_id, bible=_bible())
        assert second["already"] is True

        # 连点两次「确认」送回来的还是那份草案：内容没变，应当幂等接受，
        # 而不是因为 design_status 从 proposed 变成 confirmed 就当成新版本拒绝。
        third = await service.confirm_architecture(
            session, draft_id, document=_document(), bible=_bible()
        )
        assert third["already"] is True
        assert third["document"]["design_status"] == "confirmed"


@pytest.mark.asyncio
async def test_confirm_refuses_a_different_document_after_confirmation(
    client, session_factory
):
    """确认后换一份内容 = 覆盖已确认设计，必须拒绝。"""
    draft_id = await _draft(client)
    async with session_factory() as session:
        await service.write_architecture(session, draft_id, _confirmed())
        await session.commit()

    changed = _confirmed()
    changed["story_spine"]["core_causal_chain"][1]["content"] = "好友没有牺牲。"

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed):
            await service.confirm_architecture(session, draft_id, document=changed)


@pytest.mark.asyncio
async def test_reopen_turns_a_confirmed_architecture_back_into_a_draft(
    client, session_factory
):
    """确认后想重做，必须先退回草案；退回不会丢掉这一份内容。"""
    draft_id = await _draft(client)
    async with session_factory() as session:
        await service.confirm_architecture(
            session, draft_id, document=_document(), bible=_bible()
        )
        await session.commit()

    async with session_factory() as session:
        result = await service.reopen_architecture(session, draft_id)
        assert result["confirmed"] is False
        assert result["already"] is False
        assert result["document"]["design_status"] == "proposed"
        assert result["document"]["metadata"]["confirmed_at"] is None
        assert result["document"]["metadata"]["previous_confirmed_at"]
        assert result["document"]["metadata"]["reopened_at"]
        # 内容没被清空：作者眼前还是那一份，改不改由他决定。
        assert result["document"]["story_spine"]["core_causal_chain"]

        # 已经是草案时再退一次是幂等：不重复记「上一次确认时间」。
        second = await service.reopen_architecture(session, draft_id)
        assert second["already"] is True
        assert second["document"]["metadata"]["previous_confirmed_at"]

        # 退回之后可以确认重新生成的版本。
        again = await service.confirm_architecture(
            session, draft_id, document=result["document"], bible=_bible()
        )
        assert again["confirmed"] is True


@pytest.mark.asyncio
async def test_reopen_is_refused_once_a_formal_plan_exists(client, session_factory):
    """章节与正式规划都是照着架构写的，建书后不允许覆盖。"""
    draft_id = await _draft(client)
    async with session_factory() as session:
        await service.confirm_architecture(
            session, draft_id, document=_document(), bible=_bible()
        )
        plan_id = (
            await session.execute(
                text(
                    """
                    INSERT INTO plan_versions (project_id, version, kind, plan_snapshot)
                    VALUES (:pid, 1, 'initial', '{}'::jsonb)
                    RETURNING id
                    """
                ),
                {"pid": draft_id},
            )
        ).scalar_one()
        await session.execute(
            text(
                "UPDATE projects SET current_plan_version_id = :vid WHERE id = :pid"
            ),
            {"vid": plan_id, "pid": draft_id},
        )
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as excinfo:
            await service.reopen_architecture(session, draft_id)
        assert excinfo.value.details.get("gate") == "architecture_locked"


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_generate_requires_genesis(client):
    """架构要回答「从这一刻出发故事怎么走完」，没有 Genesis 只能凭空造开局。"""
    draft_id = await _draft(client)
    response = await client.post(
        f"/api/projects/{draft_id}/architecture/generate", json={}
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "HARD_VALIDATION_FAILED"


@pytest.mark.asyncio
async def test_reopen_endpoint_returns_a_draft_and_keeps_the_content(
    client, session_factory
):
    draft_id = await _draft(client)
    async with session_factory() as session:
        await service.confirm_architecture(
            session, draft_id, document=_document(), bible=_bible()
        )
        await session.commit()

    response = await client.post(f"/api/projects/{draft_id}/architecture/reopen")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["confirmed"] is False
    assert body["design_status"] == "proposed"
    assert body["can_reopen"] is True
    assert body["document"]["story_spine"]["core_causal_chain"]

    # 再读一次：退回的状态确实落库了，而不是只改了这一份返回体。
    after = await client.get(f"/api/projects/{draft_id}/architecture")
    assert after.json()["confirmed"] is False


@pytest.mark.asyncio
async def test_get_architecture_is_empty_for_a_fresh_draft(client):
    draft_id = await _draft(client)
    response = await client.get(f"/api/projects/{draft_id}/architecture")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["document"] is None
    assert body["confirmed"] is False


# ---------------------------------------------------------------------------
# 建书
# ---------------------------------------------------------------------------
def _complete_payload(draft_id: str) -> dict:
    return {
        "title": "停摆怀表",
        "seed_idea": IDEA,
        "genre_primary": "suspense",
        "platform_id": "fanqie",
        "world_bible": {
            "world_rules": [{"rule": "末世已经发生"}],
            "power_system": {"name": "怀表回溯"},
            "hidden_truth": "好友其实早就知道手表的存在",
            "factions": [],
            "characters": [{"character_id": "protagonist"}, {"character_id": "friend"}],
        },
        "characters": [
            {"name": "陈默", "role": "protagonist"},
            {"name": "林岸", "role": "supporting"},
        ],
        "factions": [],
        "plan": {
            "volume_title": "第一卷：停摆",
            "volume_goal": "活过第一夜",
            "chapters": [
                {
                    "chapter_no": 1,
                    "title": "第一章 钟楼",
                    "goal_text": "发现怀表停摆",
                    "conflict": "外面有人敲门",
                    "hook_text": "怀表倒转",
                    "scenes": [
                        {
                            "seq": 1,
                            "location_name": "钟楼",
                            "goal_text": "查明停摆原因",
                            "conflict": "时间不够",
                            "summary": "两人在钟楼里等天亮",
                            "beats": [{"beat_type": "action", "summary": "推开门"}],
                        }
                    ],
                }
            ],
        },
        "project_id": draft_id,
    }


@pytest.mark.asyncio
async def test_complete_persists_the_confirmed_architecture(client, session_factory):
    draft_id = await _draft(client)
    payload = _complete_payload(draft_id)
    payload["architecture"] = _confirmed()

    response = await client.post("/api/onboarding/complete", json=payload)
    assert response.status_code == 200, response.text
    project_id = response.json()["project_id"]

    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT narrative_architecture FROM projects WHERE id = :pid"),
                {"pid": project_id},
            )
        ).mappings().one()
        snapshot = (
            await session.execute(
                text(
                    "SELECT snapshot FROM state_snapshots "
                    "WHERE project_id = :pid AND kind = 'initial'"
                ),
                {"pid": project_id},
            )
        ).mappings().one()

    assert row["narrative_architecture"]["design_status"] == "confirmed"
    assert row["narrative_architecture"]["metadata"]["confirmed_at"]
    # 架构不是状态，不进快照；但快照要能回答「按哪份设计写的」。
    body = snapshot["snapshot"]
    assert "architecture" not in body
    assert body["source_refs"]["architecture_version"] == "1.0"
    assert body["source_refs"]["architecture_confirmed_at"]


@pytest.mark.asyncio
async def test_complete_refuses_an_unconfirmed_architecture(client, session_factory):
    draft_id = await _draft(client)
    payload = _complete_payload(draft_id)
    payload["architecture"] = _document()  # 有内容，但还没确认

    response = await client.post("/api/onboarding/complete", json=payload)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "HARD_VALIDATION_FAILED"

    async with session_factory() as session:
        project = (
            await session.execute(
                text("SELECT status, narrative_architecture FROM projects WHERE id = :pid"),
                {"pid": draft_id},
            )
        ).mappings().one()

    assert project["status"] == "planning"
    assert project["narrative_architecture"] is None


# ---------------------------------------------------------------------------
# 规划约束
# ---------------------------------------------------------------------------
def test_architecture_block_keeps_main_threads_parallel():
    """双主线不是主次关系：写成「主线的附属剧情」会在细纲阶段就被打脸。"""
    from app.services.onboarding import _architecture_block

    block = _architecture_block(_document())
    assert "并列关系" in block
    assert "好友拯救线" in block
    assert "末世真相调查线" in block


def test_architecture_block_forbids_deciding_open_questions():
    """未决事项是「这三章不许替作者拍板」的清单。"""
    from app.services.onboarding import _architecture_block

    block = _architecture_block(_document())
    assert "尚未决定的决定" in block
    assert "不要替作者拍板" in block
    assert "时间回溯的基本机制" in block


def test_architecture_block_lists_prohibited_endings():
    from app.services.onboarding import _architecture_block

    block = _architecture_block(_document())
    assert "禁止的结局方向" in block


@pytest.mark.asyncio
async def test_truncated_output_is_retried_instead_of_accepted(monkeypatch):
    """截断不能算「成功」：它丢掉的正好是结尾要求那一整块。

    本地模型长输出会硬截在 8195 字符，前半部分其实是完整的，所以
    `_salvage_truncated` 会把它修好。修好之后如果直接 return，就再也不会
    重试——作者拿到的是一份没有「最后必须交付什么」的架构。所以截断要重试。
    """
    full = json.dumps(_document(), ensure_ascii=False)
    truncated = full[: int(len(full) * 0.55)]
    prompts: list[str] = []

    async def fake_chat(**kwargs):
        prompts.append(kwargs["messages"][-1]["content"])
        if len(prompts) == 1:
            return GatewayResponse(
                content=truncated,
                parsed_json=None,
                node="onboarding",
                provider="local",
                model="fake-model",
                latency_ms=1,
            )
        return GatewayResponse(
            content=full,
            parsed_json=json.loads(full),
            node="onboarding",
            provider="local",
            model="fake-model",
            latency_ms=1,
        )

    monkeypatch.setattr(service.model_gateway, "chat_completion", fake_chat)
    result = await service.compile_architecture(kernel={}, bible=_bible())

    assert len(prompts) == 2, "截断后必须再问一次"
    assert "紧凑" in prompts[1], "重试时要明确要求压缩长度，否则还会截断"
    assert result["source"] == "model"
    assert not any("截断" in p["issue"] for p in result["problems"])


@pytest.mark.asyncio
async def test_two_truncated_outputs_fall_back_to_the_salvaged_half(monkeypatch):
    """两次都截断：不硬失败，交差一份带标注的半成品。"""
    full = json.dumps(_document(), ensure_ascii=False)
    truncated = full[: int(len(full) * 0.55)]

    async def fake_chat(**kwargs):
        return GatewayResponse(
            content=truncated,
            parsed_json=None,
            node="onboarding",
            provider="local",
            model="fake-model",
            latency_ms=1,
        )

    monkeypatch.setattr(service.model_gateway, "chat_completion", fake_chat)
    result = await service.compile_architecture(kernel={}, bible=_bible())

    assert result["source"] == "model"
    assert any("截断" in p["issue"] for p in result["problems"])
    # 半成品也要补上 key 和 metadata，否则前端拿到的是残缺结构
    assert "story_id" in result["document"]["metadata"]
    assert all(t["local_key"] for t in result["document"]["narrative_threads"])


def test_character_arcs_with_starting_flaw_alias_validates():
    """测试模型输出 starting_flaw 时自愈映射为 starting_flaw_or_baseline，不报 500 验证错误"""
    from app.schemas.architecture import ArchitectureGenerateResponse, CharacterArcPlan

    # 1. 直接校验 CharacterArcPlan
    arc_data = {
        "character_id": "char_protagonist",
        "narrative_role": "核心",
        "starting_flaw": "谨慎求生依赖林远",
        "arc_stages": [
            {
                "stage_id": "arc_p_1",
                "stage_name": "震惊绝望期",
                "trigger_event": "林远惨死",
                "behavioral_and_emotional_shift": "接受重置",
            }
        ],
    }
    plan = CharacterArcPlan.model_validate(arc_data)
    assert plan.starting_flaw_or_baseline == "谨慎求生依赖林远"

    # 2. 校验整包 normalize_architecture 与 ArchitectureGenerateResponse
    raw = _document()
    raw["character_arcs"] = [arc_data]
    doc, problems = service.normalize_architecture(raw)
    resp = ArchitectureGenerateResponse.model_validate({"document": doc, "source": "model", "problems": problems})
    assert len(resp.document.character_arcs) == 1
    assert resp.document.character_arcs[0].starting_flaw_or_baseline == "谨慎求生依赖林远"
