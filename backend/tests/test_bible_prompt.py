"""世界观生成的「模板回声」回归用例。

背景（2026-10-28 线上日志复盘）：`generate_world_bible` 的 JSON 骨架里写的是真实
示例值（苏青青 / 赵崇山 / 摆脱家族联姻操控 / 吞并主角所属产业以换取晋升丹药），
模型把它们当正文逐字照抄，于是一本末世书的配角写着都市联姻、反派要「晋升丹药」；
同时骨架强制「第1-5阶·境界」，逼模型给末世题材编出一条修仙阶梯。

这组用例锁住三件事：
1. 骨架里不许再出现示例值（否则下一次改 prompt 会原样复发）；
2. 非阶梯题材的力量体系不许出现修仙语域，命中要定向重试；
3. 兜底模板也必须与题材匹配。
"""

from __future__ import annotations

import pytest

from app.services import onboarding


def _bible(*, ps_name: str, ps_desc: str, levels: list[dict], deuteragonist: dict) -> dict:
    return {
        "power_system": {"name": ps_name, "description": ps_desc, "levels": levels},
        "factions": [
            {"name": "幸存者营地", "stance": "主角所在", "motto": "活下去", "strength": "补给"},
        ],
        "characters": [
            {
                "name": "林寻",
                "role": "protagonist",
                "core_desire": "救回好友",
                "core_fear": "记忆崩解",
                "flaw": "把所有人当变量",
                "traits": ["执拗"],
                "speech_style": "短句",
                "initial_level": 1,
            },
            deuteragonist,
        ],
        "hidden_truth": "末世是筛选实验",
        "world_rules": [{"rule_type": "power_conservation", "description": "回溯不创造资源"}],
    }


_CLEAN_CHAR = {
    "name": "陈默",
    "role": "deuteragonist",
    "core_desire": "把主角送出城",
    "core_fear": "自己的死毫无意义",
    "flaw": "习惯替别人做决定",
    "traits": ["仗义"],
    "speech_style": "粗声粗气",
    "initial_level": 1,
}

_ECHOED_CHAR = {
    "name": "苏青青",
    "role": "deuteragonist",
    "core_desire": "摆脱家族联姻操控",
    "core_fear": "连累唯一信任的人",
    "flaw": "偶尔过度敏感戒备",
    "traits": ["敏锐"],
    "speech_style": "言辞犀利",
    "initial_level": 1,
}


async def _capture_prompt(monkeypatch, **kwargs) -> str:
    seen: list[str] = []

    async def fake_attempt(messages, **_kwargs):
        seen.append("\n".join(m["content"] for m in messages))

    monkeypatch.setattr(onboarding, "_bible_attempt", fake_attempt)
    await onboarding.generate_world_bible(None, **kwargs)  # type: ignore[arg-type]
    assert seen, "prompt 没有被捕获"
    return seen[0]


@pytest.mark.asyncio
async def test_bible_prompt_has_no_template_examples(monkeypatch):
    prompt = await _capture_prompt(
        monkeypatch,
        title="我在末世无限读档",
        seed_idea="主角和好友在末世生存，好友为救他牺牲，他捡到一块能回溯时间的手表。",
        genre_primary="time_loop",
        platform_id="qidian",
        protagonist_name="林寻",
    )
    for marker in onboarding._BIBLE_ECHO_MARKERS:
        assert marker not in prompt, f"骨架里又写回了示例值「{marker}」"
    # 骨架必须是占位符，模型才知道要替换
    assert "<" in prompt and "占位符" in prompt
    # 创意核心要被点名要求写进角色
    assert "牺牲的好友" in prompt


@pytest.mark.asyncio
async def test_power_system_guidance_is_genre_aware(monkeypatch):
    loop_prompt = await _capture_prompt(
        monkeypatch,
        title="末世读档",
        seed_idea="末世 + 时间回溯",
        genre_primary="time_loop",
        platform_id="qidian",
    )
    assert "没有修炼等级" in loop_prompt
    assert "禁止出现" in loop_prompt

    xianxia_prompt = await _capture_prompt(
        monkeypatch,
        title="剑起青云",
        seed_idea="杂役少年得剑灵传承",
        genre_primary="xianxia",
        platform_id="qidian",
    )
    assert "自带力量阶梯" in xianxia_prompt


@pytest.mark.asyncio
async def test_echoed_bible_triggers_one_targeted_retry(monkeypatch):
    """第一次抄模板 -> 定向重试 -> 第二次干净 -> 采用第二次，且只重试一次。"""
    calls: list[list[dict]] = []
    echoed = _bible(
        ps_name="灵枢境界",
        ps_desc="以灵枢为核心的修炼体系",
        levels=[{"level": 1, "name": "感知期", "feature": "感知灵气"}],
        deuteragonist=_ECHOED_CHAR,
    )
    clean = _bible(
        ps_name="读档规则",
        ps_desc="回溯只搬运过程，不取消既定死亡",
        levels=[{"level": 1, "name": "单点回退", "feature": "回到死亡前数分钟"}],
        deuteragonist=_CLEAN_CHAR,
    )

    async def fake_attempt(messages, **_kwargs):
        calls.append(messages)
        return echoed if len(calls) == 1 else clean

    monkeypatch.setattr(onboarding, "_bible_attempt", fake_attempt)

    result = await onboarding.generate_world_bible(
        None,  # type: ignore[arg-type]
        title="我在末世无限读档",
        seed_idea="末世 + 时间回溯",
        genre_primary="time_loop",
        platform_id="qidian",
        protagonist_name="林寻",
    )

    assert len(calls) == 2, "命中问题必须只重试一次"
    assert result.power_system["name"] == "读档规则"
    assert result.characters[1]["name"] == "陈默"
    # 重试请求必须把问题点回灌给模型，而不是原样再抽一次
    retry_text = "\n".join(m["content"] for m in calls[1])
    assert "苏青青" in retry_text
    assert "修仙词汇" in retry_text


@pytest.mark.asyncio
async def test_dirty_after_retry_falls_back_to_genre_template(monkeypatch):
    """两次都不干净时不能把脏数据落库，必须换成题材兜底。"""

    async def fake_attempt(messages, **_kwargs):
        return _bible(
            ps_name="灵枢境界",
            ps_desc="以灵枢为核心的修炼体系",
            levels=[{"level": 1, "name": "淬体期", "feature": "强化骨骼"}],
            deuteragonist=_ECHOED_CHAR,
        )

    monkeypatch.setattr(onboarding, "_bible_attempt", fake_attempt)

    result = await onboarding.generate_world_bible(
        None,  # type: ignore[arg-type]
        title="我在末世无限读档",
        seed_idea="末世 + 时间回溯",
        genre_primary="time_loop",
        platform_id="qidian",
        protagonist_name="林寻",
    )
    blob = f"{result.power_system['name']}{result.power_system['description']}"
    assert not [w for w in onboarding._CULTIVATION_WORDS if w in blob]
    assert all(marker not in str(result.model_dump()) for marker in onboarding._BIBLE_ECHO_MARKERS)


@pytest.mark.asyncio
async def test_fallback_is_genre_aware(monkeypatch):
    async def no_model(messages, **_kwargs):
        return None

    monkeypatch.setattr(onboarding, "_bible_attempt", no_model)

    loop_bible = await onboarding.generate_world_bible(
        None,  # type: ignore[arg-type]
        title="末世读档",
        seed_idea="末世 + 时间回溯",
        genre_primary="time_loop",
        platform_id="qidian",
        protagonist_name="林寻",
    )
    text = str(loop_bible.model_dump())
    assert "青云宗" not in text
    assert not [w for w in onboarding._CULTIVATION_WORDS if w in str(loop_bible.power_system)]

    xianxia_bible = await onboarding.generate_world_bible(
        None,  # type: ignore[arg-type]
        title="剑起青云",
        seed_idea="杂役少年得剑灵传承",
        genre_primary="xianxia",
        platform_id="qidian",
        protagonist_name="陆玄",
    )
    assert xianxia_bible.power_system["levels"]


def test_neutral_plan_template_has_no_cultivation_words():
    """Planner 的样例/兜底也不能是修仙故事，否则细纲会整段串味。"""
    chapters = onboarding._plan_chapters(6, hints=False, genre_primary="time_loop")
    blob = str(chapters)
    hits = [w for w in onboarding._CULTIVATION_WORDS if w in blob]
    assert not hits, f"非阶梯题材的细纲模板出现修仙词：{hits}"
    assert "青云宗" not in blob
    for chapter in chapters:
        assert len(chapter["scenes"][0]["beats"]) == 6
        assert chapter["scenes"][0]["beats"][-1]["beat_type"] == "cliffhanger"
