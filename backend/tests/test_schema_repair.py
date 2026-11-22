import pytest
from pydantic import BaseModel, Field

from app.core.schema_repair import align_dict_to_schema
from app.schemas.contract_v2 import (
    CharacterVoiceGuard,
    SemanticGuardrailsLLMOutput,
    StyleAndToneGuard,
)


class SimpleChild(BaseModel):
    user_name: str
    target_count: int


class SimpleParent(BaseModel):
    title: str
    child_items: list[SimpleChild]
    summary_text: str = Field(min_length=1)


def test_align_exact_case_from_logs():
    """测试实测日志中真实发生的两处漂移：
    1. character_voice_guards[0]._reflect -> must_reflect
    2. style_and_tone_guard.jargon_or_cliches -> banned_jargon_or_cliches
    """
    raw_llm_json = {
        "character_voice_guards": [
            {
                "character_id": "char_protagonist_01",
                "character_name": "林远",
                "_reflect": ["危机本能反应极快", "对生存资源有肌肉记忆"],
                "forbidden_ooc": ["在废墟中大声歌唱", "对敌人产生无原则同情"],
            }
        ],
        "style_and_tone_guard": {
            "tone_rules": ["冷峻压抑", "镜头紧贴主角"],
            "jargon_or_cliches": ["恐怖如斯", "嘴角泛起一丝冷笑"],
        },
        "baseline_conflict_warnings": [],
    }

    # 在未修复前，直接 model_validate 必然抛出 ValidationError
    with pytest.raises(Exception):
        SemanticGuardrailsLLMOutput.model_validate(raw_llm_json)

    # 运行拓扑比对自愈
    repaired, changes = align_dict_to_schema(raw_llm_json, SemanticGuardrailsLLMOutput)

    assert len(changes) == 2
    assert any("must_reflect" in c and "_reflect" in c for c in changes)
    assert any("banned_jargon_or_cliches" in c and "jargon_or_cliches" in c for c in changes)

    # 修复后可以成功通过原生 Pydantic 校验
    output = SemanticGuardrailsLLMOutput.model_validate(repaired)
    assert output.character_voice_guards[0].must_reflect == [
        "危机本能反应极快",
        "对生存资源有肌肉记忆",
    ]
    assert output.style_and_tone_guard.banned_jargon_or_cliches == [
        "恐怖如斯",
        "嘴角泛起一丝冷笑",
    ]


def test_align_single_candidate_and_positional():
    """测试单候选消去律与相对位置匹配"""
    data = {
        "title": "测试工程",
        "children": [  # 漂移: child_items 变成了 children
            {"username": "alice", "count": 10},  # 漂移: user_name -> username, target_count -> count
        ],
        "summary": "概要内容",  # 漂移: summary_text -> summary
    }

    repaired, changes = align_dict_to_schema(data, SimpleParent)
    validated = SimpleParent.model_validate(repaired)
    assert validated.title == "测试工程"
    assert validated.child_items[0].user_name == "alice"
    assert validated.child_items[0].target_count == 10
    assert validated.summary_text == "概要内容"


def test_no_changes_on_already_valid_dict():
    """测试已经符合规范的字典不会被无故修改"""
    data = {
        "title": "合法标题",
        "child_items": [{"user_name": "bob", "target_count": 5}],
        "summary_text": "已有总结",
    }
    repaired, changes = align_dict_to_schema(data, SimpleParent)
    assert changes == []
    assert repaired == data
