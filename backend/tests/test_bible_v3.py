"""Story Bible v3：规格驱动骨架 + 分表存储 + 两阶段扩写的纯函数回归。

为什么这些用例值得存在
----------------------
这套设计把「哪些字段在骨架阶段生成」收进一份规格表（`BIBLE_BLUEPRINT_SPEC`），
再用 Pydantic 模型反推两份 JSON Schema。收益是零维护，**代价是漂移不会报错**：

* 规格里写了一个模型上不存在的字段 → 模型永远不输出它，Schema 里也没有，
  于是那个字段在整条链路上静默为空；
* 规格漏了一个字段 → 它落进「扩写字段」，骨架阶段没人写，扩写阶段才补，
  骨架就不完整；
* 扩写 Schema 误把骨架字段包含进去 → 模型重复输出，`upsert_entities` 又按
  「扩写只能补空」跳过，白烧 token。

所以这里钉住的是**规格与模型的一致性**、**两份 Schema 的互补性**，以及
**投影/归一化不丢 v3 独有字段**——这四条一旦破了，界面上只会显示空白，
没有任何报错。
"""

from __future__ import annotations

import json

import pytest

from app.schemas.bible_v3 import (
    BIBLE_MODULES,
    MODULE_ID_FIELD,
    MODULE_MODELS,
    BibleAggregate,
    BibleCharacter,
    BibleLocation,
    BibleRule,
    BibleWorld,
)
from app.services import bible_pipeline as pipeline
from app.services.bible_spec import (
    BIBLE_BLUEPRINT_SPEC,
    build_blueprint_schema,
    build_expansion_schema,
    expansion_fields,
    skeleton_fields,
    validate_spec,
)
from app.services.bible_store import flatten_paths, from_legacy_document


# ---------------------------------------------------------------------------
# 规格与模型：不能有两处真相
# ---------------------------------------------------------------------------
def test_spec_matches_the_models():
    """规格里的每个字段名都必须真实存在于模型上。"""
    assert validate_spec() == []


def test_spec_covers_every_module():
    assert set(BIBLE_BLUEPRINT_SPEC["modules"]) == set(BIBLE_MODULES)


def test_skeleton_and_expansion_fields_are_complementary():
    """骨架字段与扩写字段必须互补且不重叠，并集 = 模型全部业务字段。"""
    for module in BIBLE_MODULES:
        model = MODULE_MODELS[module]
        skeleton = set(skeleton_fields(module))
        expansion = set(expansion_fields(module))
        assert skeleton & expansion == set(), f"{module} 的骨架与扩写字段重叠"

        # 只排除三类别扭：只在内存里用的 field_sources、后端推导的派生字段，
        # 以及横跨全部模块的生命周期字段 stage（它既不是「骨架内容」，也不该由
        # 扩写波次改写；只在骨架登记与「调度上场」时设置）。
        excluded = {"field_sources", "stage"}
        if module == "characters":
            excluded.add("narrative_anchor")
        expected = set(model.model_fields) - excluded
        assert skeleton | expansion == expected, f"{module} 有字段两头都不管"


def test_blueprint_schema_only_carries_skeleton_fields():
    schema = build_blueprint_schema()
    assert set(schema["properties"]) >= set(BIBLE_MODULES)
    # 表级字段：哪些模块不适用、哪些决策留待以后。
    assert {"not_applicable_modules", "open_decisions"} <= set(schema["properties"])

    char_props = schema["properties"]["characters"]["items"]["properties"]
    # 骨架字段 + 横跨所有模块的 stage（inactive 是合法答案）。 
    assert set(char_props) == set(skeleton_fields("characters")) | {"stage"}
    assert char_props["stage"]["enum"] == ["active", "inactive"]
    # 扩写字段绝不能出现在骨架 Schema 里，否则模型会在骨架阶段就开始写细节。
    assert "appearance" not in char_props
    assert "voice_profile" not in char_props

    loc_props = schema["properties"]["locations"]["items"]["properties"]
    assert "sensory_detail" not in loc_props
    assert set(loc_props) == set(skeleton_fields("locations")) | {"stage"}


def test_blueprint_schema_requires_all_four_world_texts():
    """世界四段是骨架正文，不能因为模型有默认值就变成「可省略」。

    旧 Schema 只把 `world_id` / `name` 列进 required，模型于是只回一句
    `core_premise`，页面和审计里就出现 background/setting 为空、summary
    复制 core_premise 的错位。骨架阶段必须强制模型把四段都写出来。
    """
    world_item = build_blueprint_schema()["properties"]["worlds"]["items"]
    assert set(world_item["required"]) >= {
        "core_premise",
        "background",
        "setting",
        "summary",
    }
    # summary 在模型里是 Optional（兼容老数据 NULL），生成 Schema 必须是纯 string。
    assert world_item["properties"]["summary"]["type"] == "string"


def test_expansion_schema_only_requires_the_business_id():
    schema = build_expansion_schema(["characters", "mysteries"])
    char_item = schema["properties"]["characters"]["items"]
    # 只强制 ID：扩写允许某个实体这次先不改。
    assert char_item["required"] == ["character_id"]
    props = char_item["properties"]
    assert "character_id" in props
    assert "appearance" in props
    # 骨架字段不再要求模型复述。
    assert "core_contrast" not in props
    assert "baseline_goal" not in props

    mystery_props = schema["properties"]["mysteries"]["items"]["properties"]
    assert "reveal_plan" in mystery_props
    assert "title" not in mystery_props


def test_expansion_schema_rejects_unknown_module():
    with pytest.raises(KeyError):
        build_expansion_schema(["dragons"])


def test_every_module_has_a_business_id_field():
    assert set(MODULE_ID_FIELD) == set(BIBLE_MODULES)
    for module, field_name in MODULE_ID_FIELD.items():
        assert field_name in MODULE_MODELS[module].model_fields


# ---------------------------------------------------------------------------
# 波次调度：单独重试是硬要求
# ---------------------------------------------------------------------------
def test_wave_selection_defaults_to_all():
    assert pipeline.normalize_waves(None) == ("wave1", "wave2a", "wave2b", "wave2c")
    assert pipeline.normalize_waves([]) == ("wave1", "wave2a", "wave2b", "wave2c")


def test_wave_selection_keeps_a_fixed_order():
    """调用方给的顺序不能决定执行顺序：Wave 1 永远是前置。"""
    assert pipeline.normalize_waves(["wave2b", "wave1"]) == ("wave1", "wave2b")
    assert pipeline.normalize_waves(["wave2c"]) == ("wave2c",)


def test_unknown_wave_fails_loudly():
    with pytest.raises(ValueError):
        pipeline.normalize_waves(["wave9"])


def test_optional_module_answered_empty_is_not_a_failure():
    """可空模块回 `[]` 是答案（这本书没有势力），不是失败。

    标成 failed 会让整份 Bible 永远停在 blueprint_ready：作者看到「失败」反复
    点重试，模型每次都回 `[]`，永远补不出东西。
    """
    assert pipeline._empty_answer_status("relationships") == "not_applicable"
    assert pipeline._empty_answer_status("factions") == "not_applicable"
    # 必填模块回空说明这一路没写出来，保持原状留给重试。
    assert pipeline._empty_answer_status("characters") is None
    assert pipeline._empty_answer_status("mysteries") is None


def test_wave_modules_cover_every_module_exactly_once():
    seen: list[str] = []
    for modules in pipeline.WAVE_MODULES.values():
        seen.extend(modules)
    assert sorted(seen) == sorted(BIBLE_MODULES)


# ---------------------------------------------------------------------------
# 骨架自检
# ---------------------------------------------------------------------------
def _blueprint(**overrides):
    payload = {
        "characters": [
            {
                "character_id": "char_protagonist",
                "name": "陆沉",
                "role_tier": "protagonist",
                "gender": "男",
                "age": "27",
                "public_identity": "三号配给站的夜班值守员",
                "core_contrast": "对陌生人极度警惕，却会为一只流浪猫绕路",
                "baseline_goal": "查清妹妹失踪那晚的配给记录",
                "narrative_value": "唯一记得旧编号体系的人",
            },
            {
                "character_id": "char_02",
                "name": "林巡查官",
                "role_tier": "antagonist",
                "gender": "女",
                "age": "34",
                "public_identity": "第七区配给巡查官",
                "core_contrast": "口头讲规矩，实际按人情分货",
                "baseline_goal": "在年度考核前把亏空补平",
                "narrative_value": "直接卡住主角查记录的唯一权限人",
            },
            # 次要档位：档案可以写全，但只强制最简字段（见下方档位用例）。
            {
                "character_id": "char_03",
                "name": "老周",
                "role_tier": "supporting",
                "gender": "男",
                "age": "45",
                "public_identity": "配给站门口修鞋的",
                "core_contrast": "话不多，但总记得主角的鞋底",
                "baseline_goal": "把修好的鞋送到主角手里",
                "narrative_value": "开篇世界的生活质感，主角的第一个同行者",
            },
        ],
        "locations": [
            {"location_id": "loc_01", "name": "配给站"},
            {"location_id": "loc_02", "name": "三号闸门"},
            {"location_id": "loc_03", "name": "旧钟楼"},
        ],
    }
    payload.update(overrides)
    return payload


def test_clean_skeleton_has_no_problems():
    assert pipeline._skeleton_problems(_blueprint(), []) == []


def test_partially_copied_world_texts_are_flagged():
    """四段里只要有两段相同就算复制——不必等到四段全一样。

    模型最常见的偷懒是 `background` 抄 `setting`，或者 `summary` 抄
    `core_premise`；剩下两段是真的，页面上看着「写全了」，实际有两段是回声。
    """
    world = {
        "world_id": "world_01",
        "name": "潮汐城邦",
        "world_type": "fictional",
        "core_premise": "潮汐电网停摆，阶层秩序随之崩塌",
        "background": "黑雾之前，城邦靠潮汐电网维持三百年配给秩序",
        "setting": "黑雾之前，城邦靠潮汐电网维持三百年配给秩序",
        "summary": "黑雾吞掉世界后，一座靠配给站活着的城邦。",
    }
    problems = pipeline._skeleton_problems(_blueprint(worlds=[world]), [])
    assert any("互相复制" in p and "世界背景" in p and "当前世界表象" in p for p in problems)


def test_missing_world_text_is_flagged():
    world = {
        "world_id": "world_01",
        "name": "潮汐城邦",
        "world_type": "fictional",
        "core_premise": "潮汐电网停摆，阶层秩序随之崩塌",
        "background": "黑雾之前的三百年配给秩序",
        "setting": "",
        "summary": "黑雾吞掉世界后，一座靠配给站活着的城邦。",
    }
    problems = pipeline._skeleton_problems(_blueprint(worlds=[world]), [])
    assert any("当前世界表象" in p for p in problems)


def test_minor_characters_need_gender_and_narrative_value_but_not_age():
    """次要档位最小集 = 名字 + 身份 + 性别 + 叙事功能（`MINIMAL_PROFILE_FIELDS`）。

    老周不给 age / core_contrast / baseline_goal，骨架自检不报缺字段——强迫一次性
    角色写全档案只会逼模型编造。但 gender 与 narrative_value 是骨架级事实：
    缺了正文只能猜代词、或这个人就没了存在理由。
    """
    payload = _blueprint()
    payload["characters"][2] = {
        "character_id": "char_03",
        "name": "老周",
        "role_tier": "minor",
        "gender": "男",
        "public_identity": "配给站门口修鞋的",
        "narrative_value": "提供开局世界的生活质感，顺带点出配给站的门禁规矩",
    }
    problems = pipeline._skeleton_problems(payload, [])
    assert not any("角色「老周」缺少" in p for p in problems)


def test_minor_character_without_gender_or_narrative_value_is_flagged():
    """次要档位缺性别 / 叙事功能必须报——只剩名字的人不该出现在骨架里。"""
    payload = _blueprint()
    payload["characters"][2] = {
        "character_id": "char_03",
        "name": "老周",
        "role_tier": "minor",
        "public_identity": "配给站门口修鞋的",
    }
    problems = pipeline._skeleton_problems(payload, [])
    joined = next(p for p in problems if "角色「老周」缺少" in p)
    assert "gender" in joined
    assert "narrative_value" in joined


def test_opening_pack_minor_on_stage_needs_minimal_profile_with_gender_and_function():
    """开局包（minimal）：柳四式 supporting 在场人物给最小集即可，不要求年龄/外貌。

    真实日志复现的形状：Schema 曾告诉模型次要档位留空是正常答案，而旧校验对
    所有人套 CORE_PROFILE_FIELDS，于是同一份输出必报一条假问题。现在最小集
    明确包含 gender 与 narrative_value，其余（age / core_contrast / baseline_goal）
    仍可留空。
    """
    payload = _blueprint()
    payload["characters"][2] = {
        "character_id": "chr_liu_si",
        "name": "柳四",
        "role_tier": "supporting",
        "gender": "男",
        "public_identity": "长明街昼夜便利店的午夜清点员",
        "narrative_value": "用一句抱怨把便利店的夜班规矩和主角的处境交代出来",
    }
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert not any("柳四" in p for p in problems)


def test_opening_pack_minor_missing_gender_is_flagged():
    """开局包里的 active 次要角色缺性别同样要报，不能因为档位低就放过。"""
    payload = _blueprint()
    payload["characters"][2] = {
        "character_id": "chr_liu_si",
        "name": "柳四",
        "role_tier": "supporting",
        "public_identity": "长明街昼夜便利店的午夜清点员",
        "narrative_value": "用一句抱怨把便利店的夜班规矩和主角的处境交代出来",
    }
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert any("角色「柳四」缺少 gender" in p for p in problems)
    assert not any("角色「柳四」缺少 narrative_value" in p for p in problems)


def test_opening_pack_core_tier_missing_profile_is_flagged():
    """开局包里标成 antagonist 的人是核心档位，缺档案仍必须报。"""
    payload = _blueprint()
    payload["characters"][2] = {
        "character_id": "chr_liu_si",
        "name": "柳四",
        "role_tier": "antagonist",
        "public_identity": "长明街昼夜便利店的午夜清点员",
    }
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert any("角色「柳四」缺少 gender" in p for p in problems)


def test_bible_gate_minor_character_missing_gender_is_blocking_but_age_is_not():
    """确认闸门同样分档：次要档位缺年龄/外貌不拦，缺性别或叙事功能必须拦。"""
    from app.services.quality.bible_gate import (
        check_bible_blueprint_report,
        check_bible_report,
    )

    bible = {
        "characters": [
            {
                "character_id": "chr_liu_si",
                "name": "柳四",
                "role_tier": "supporting",
                "gender": "男",
                "public_identity": "午夜清点员",
                "narrative_value": "用一句抱怨交代便利店的夜班规矩",
            }
        ],
        "locations": [
            {"location_id": "loc_01", "name": "便利店", "strategic_value": "开局现场"}
        ],
    }
    for report in (check_bible_blueprint_report(bible), check_bible_report(bible)):
        assert not any(
            "柳四" in p and any(a in p for a in ("age", "appearance"))
            for p in report.blocking
        )

    bible["characters"][0].pop("gender")
    bible["characters"][0].pop("narrative_value")
    for report in (check_bible_blueprint_report(bible), check_bible_report(bible)):
        assert any("柳四" in p and "gender" in p for p in report.blocking)
        assert any("柳四" in p and "narrative_value" in p for p in report.blocking)


def test_bible_gate_ignores_inactive_character_missing_gender():
    """inactive 是创意里抽出来的未登台后备人物，缺性别/叙事功能不查。"""
    from app.services.quality.bible_gate import check_bible_blueprint_report

    bible = {
        "characters": [
            {
                "character_id": "chr_future",
                "name": "后期反派",
                "role_tier": "antagonist",
                "stage": "inactive",
            }
        ],
        "locations": [
            {"location_id": "loc_01", "name": "便利店", "strategic_value": "开局现场"}
        ],
    }
    report = check_bible_blueprint_report(bible)
    assert not any("后期反派" in p for p in report.blocking)


def test_bible_gate_core_character_missing_gender_age_blocking():
    """核心档位缺性别/年龄仍拦——分档放宽次要档位，不放宽贯穿全书的角色。"""
    from app.services.quality.bible_gate import check_bible_blueprint_report

    bible = {
        "characters": [
            {
                "character_id": "chr_xu_wen",
                "name": "许问",
                "role_tier": "protagonist",
                "public_identity": "夜班店员",
            }
        ],
        "locations": [
            {"location_id": "loc_01", "name": "便利店", "strategic_value": "开局现场"}
        ],
    }
    report = check_bible_blueprint_report(bible)
    assert any("许问" in p and "gender" in p for p in report.blocking)
    assert any("许问" in p and "age" in p for p in report.blocking)


def test_core_character_age_unknown_marker_is_accepted():
    """非人对手（怪物 / 异界投影）没有年龄时写「不详（原因）」是合法答案。

    留空会被闸门当成「模型没返回数据」拦下（见 `bible_gate` 第 6 段），
    所以提示词要求写显式标注；标注了就必须放行——骨架问题与闸门都不报。
    """
    from app.services.quality.bible_gate import check_bible_blueprint_report

    payload = _blueprint()
    antagonist = next(c for c in payload["characters"] if c["role_tier"] == "antagonist")
    antagonist["age"] = "不详（异界意志投影，无年龄概念）"
    assert pipeline._skeleton_problems(payload, []) == []

    bible = {
        "characters": [
            {
                "character_id": "char_eye",
                "name": "巨瞳",
                "role_tier": "antagonist",
                "gender": "其他",
                "age": "不详（异界意志投影，无年龄概念）",
                "public_identity": "异世界意志的具象化投影",
                "core_contrast": "无悲喜，只负责对焦锁定",
                "baseline_goal": "把穿越者拖入异世界",
                "narrative_value": "开局镜头的直接施压源",
            }
        ],
        "locations": [
            {"location_id": "loc_01", "name": "虚空", "strategic_value": "开局现场"}
        ],
    }
    report = check_bible_blueprint_report(bible)
    assert not any("巨瞳" in p for p in report.blocking)


def test_core_character_missing_age_still_blocking_with_hint():
    """真留空仍然拦，但报错文案要告诉模型/作者该怎么写，而不是只报「缺少 age」。"""
    from app.services.quality.bible_gate import check_bible_blueprint_report

    payload = _blueprint()
    antagonist = next(c for c in payload["characters"] if c["role_tier"] == "antagonist")
    antagonist["age"] = ""
    assert any("林巡查官" in p and "缺少 age" in p for p in pipeline._skeleton_problems(payload, []))

    bible = {"characters": [dict(antagonist)]}
    report = check_bible_blueprint_report(bible)
    hits = [p for p in report.blocking if "林巡查官" in p and "缺少 age" in p]
    assert hits
    assert "不详" in hits[0]


def test_core_characters_missing_profile_are_flagged():
    """核心档位缺档案必须报出来——这几个角色贯穿全书，档案不稳会跨章变性改名。"""
    payload = _blueprint()
    payload["characters"][0].pop("gender")
    problems = pipeline._skeleton_problems(payload, [])
    assert any("角色「陆沉」缺少 gender" in p for p in problems)


def test_two_protagonists_are_flagged():
    payload = _blueprint()
    payload["characters"].append(
        {"character_id": "char_04", "name": "陈默", "role_tier": "protagonist"}
    )
    problems = pipeline._skeleton_problems(payload, [])
    assert any("仅包含 1 名主角" in p for p in problems)


def test_missing_antagonist_is_flagged():
    payload = _blueprint()
    payload["characters"] = [
        c for c in payload["characters"] if c["role_tier"] != "antagonist"
    ]
    problems = pipeline._skeleton_problems(payload, [])
    assert any("antagonist" in p for p in problems)


def test_too_few_locations_are_flagged_but_not_when_not_applicable():
    payload = _blueprint(locations=[{"location_id": "loc_01", "name": "配给站"}])
    assert any("至少需要 3 个" in p for p in pipeline._skeleton_problems(payload, []))
    # 整模块声明不适用时不该再报地点数量。
    assert pipeline._skeleton_problems(payload, ["locations"]) == []


# ---------------------------------------------------------------------------
# 模型返回的容错
# ---------------------------------------------------------------------------
def test_bad_entities_are_skipped_not_fatal():
    """一条坏数据不该让整份 Bible 解析失败。"""
    raw = [
        {"character_id": "char_01", "name": "陆沉"},
        "这不是对象",
        {"name": "缺少 character_id"},
    ]
    entities = pipeline._entities("characters", raw)
    assert [e.character_id for e in entities] == ["char_01"]


def test_entities_accepts_a_non_list():
    assert pipeline._entities("characters", {"character_id": "x"}) == []
    assert pipeline._entities("characters", None) == []


def test_payload_unwraps_nested_content_string():
    class _Res:
        parsed_json = {"content": json.dumps({"worlds": []}, ensure_ascii=False)}

    assert pipeline._payload(_Res()) == {"worlds": []}


def test_payload_rejects_a_bare_string():
    class _Res:
        parsed_json = "not json"

    assert pipeline._payload(_Res()) == {}


# ---------------------------------------------------------------------------
# 投影：v3 独有字段不能在旧形状里蒸发
# ---------------------------------------------------------------------------
def _aggregate() -> BibleAggregate:
    return BibleAggregate(
        id="b1",
        project_id="p1",
        version=1,
        lifecycle_status="expanded",
        common_knowledge_baseline=["黑雾不可吸入"],
        worlds=[
            BibleWorld(
                world_id="world_01",
                name="旧世界",
                world_type="fictional",
                core_premise="黑雾之后只剩城邦",
            )
        ],
        rules=[
            BibleRule(
                rule_id="rule_01",
                name="严寒法则",
                domain="physical",
                statement="体温低于零度即冻结",
                conditions=["暴露在室外"],
                effects=["十秒内失去行动能力"],
            )
        ],
        characters=[
            BibleCharacter(
                character_id="char_01",
                name="陆沉",
                role_tier="protagonist",
                core_contrast="嘴上算计，手上救人",
                narrative_value="唯一听得懂钟声的人",
            )
        ],
        locations=[
            BibleLocation(
                location_id="loc_01",
                name="配给站",
                strategic_value="每天放粮",
                sensory_detail="铁锈混着柴油的味道",
                stable_features=["唯一的柴油发电机"],
            )
        ],
    )


def test_projection_keeps_v3_only_fields():
    document = _aggregate().to_legacy_dict()
    assert document["world"]["name"] == "旧世界"
    assert document["world"]["world_type"] == "fictional"
    assert document["world"]["world_rules"][0]["domain"] == "physical"
    assert document["world"]["world_rules"][0]["conditions"] == ["暴露在室外"]
    assert document["characters"][0]["core_contrast"] == "嘴上算计，手上救人"
    assert document["characters"][0]["narrative_value"] == "唯一听得懂钟声的人"
    assert document["locations"][0]["sensory_detail"] == "铁锈混着柴油的味道"


def test_projection_and_split_round_trip():
    """投影 -> 拆表 必须原样回到实体，否则「重新保存」会静默清空字段。"""
    groups = from_legacy_document(_aggregate().to_legacy_dict())
    assert groups["worlds"][0].name == "旧世界"
    assert groups["worlds"][0].world_type == "fictional"
    assert groups["rules"][0].domain == "physical"
    assert groups["rules"][0].effects == ["十秒内失去行动能力"]
    assert groups["characters"][0].core_contrast == "嘴上算计，手上救人"
    assert groups["characters"][0].narrative_value == "唯一听得懂钟声的人"
    assert groups["locations"][0].sensory_detail == "铁锈混着柴油的味道"
    assert groups["locations"][0].stable_features == ["唯一的柴油发电机"]


def test_world_four_texts_stay_distinct_through_projection_and_split():
    """世界的四段话各写一件事，投影与拆表都不能把它们压成同一段。

    这是骨架期最常见的复制粘贴事故：`background`/`setting`/`summary` 全被写成
    `core_premise`，页面上四行一模一样。这里钉住「各进各的列、各回各的字段」，
    这样即便某次 `to_legacy_dict()` 偷懒用 `summary or core_premise` 兜底也会被
    立刻抓到。
    """
    aggregate = BibleAggregate(
        id="b1",
        project_id="p1",
        version=1,
        worlds=[
            BibleWorld(
                world_id="world_01",
                name="潮汐城邦",
                world_type="fictional",
                core_premise="潮汐电网一旦停摆，整座城邦的阶层秩序就会崩塌",
                background="黑雾降临前，沿海城邦靠潮汐电网维持了三百年的配给秩序",
                setting="黑雾笼罩后的城邦：配给站与钟楼是唯一还亮着灯的地方",
                summary="黑雾吞掉世界后，一座靠配给站活着的城邦。",
            )
        ],
    )
    document = aggregate.to_legacy_dict()
    world = document["world"]
    assert world["core_premise"].startswith("潮汐电网")
    assert world["background"].startswith("黑雾降临前")
    assert world["setting"].startswith("黑雾笼罩后")
    assert world["summary"] == "黑雾吞掉世界后，一座靠配给站活着的城邦。"
    assert len({world["core_premise"], world["background"], world["setting"], world["summary"]}) == 4

    groups = from_legacy_document(document)
    round_tripped = groups["worlds"][0]
    assert round_tripped.core_premise == world["core_premise"]
    assert round_tripped.background == world["background"]
    assert round_tripped.setting == world["setting"]
    assert round_tripped.summary == world["summary"]


def test_legacy_document_without_v3_fields_still_splits():
    """老数据没有这些键，拆表不能因此丢必填项。"""
    groups = from_legacy_document(
        {
            "bible_version": "2.0",
            "world": {"background": "末日废土", "world_rules": []},
            "characters": [{"character_id": "c1", "name": "陆沉"}],
        }
    )
    assert groups["worlds"][0].world_id == "world_01"
    assert groups["characters"][0].character_id == "c1"
    assert groups["locations"] == []


def test_flatten_paths_uses_field_names_not_array_indexes():
    paths = flatten_paths(_aggregate())
    assert "bible.characters" in paths
    # 数组不参与路径：下游契约引用的是字段名，不是下标。
    assert not any(p.startswith("bible.characters.0") for p in paths)


# ---------------------------------------------------------------------------
# 审计提示词：Bible 有专用口径
# ---------------------------------------------------------------------------
def test_bible_audit_prompt_carries_kernel_and_document():
    from app.services.bible_audit import build_bible_audit_user_prompt

    prompt = build_bible_audit_user_prompt(
        raw_idea="奶茶店员能听见说谎顾客想喝什么",
        constraints="轻松搞笑",
        kernel={"story_premise": "店员能听见谎言"},
        bible={"characters": [{"character_id": "char_01", "name": "陈默"}]},
    )
    assert "奶茶店员能听见说谎顾客想喝什么" in prompt
    assert "店员能听见谎言" in prompt
    assert "char_01" in prompt
    # 不用 XML 标签：标签会让小模型把它们当成要复述的结构。
    assert "<kernel>" not in prompt and "<bible>" not in prompt


def test_bible_audit_prompt_survives_empty_inputs():
    from app.services.bible_audit import build_bible_audit_user_prompt

    prompt = build_bible_audit_user_prompt(raw_idea=None, kernel=None, bible=None)
    assert "（未提供）" in prompt
    # 空文档也要是合法 JSON，否则模型会照着残缺结构瞎补。
    assert "{}" in prompt


# ---------------------------------------------------------------------------
# 人物阅读顺序：主角必须在第一张卡片
# ---------------------------------------------------------------------------
def test_characters_read_back_in_importance_order():
    """库里按 `character_id` 字母序读，人物页第一眼看到的不是主角。

    `char_antagonist` / `char_key_partner` / `char_minor` 都排在
    `char_protagonist` 前面，作者打开人物页看到的第一张卡是反派。所以读回时
    按 `role_tier` 的重要性重排，同档位内仍按 ID 保证顺序稳定。
    """
    from app.schemas.bible_v3 import BibleCharacter
    from app.services.bible_store import _reading_order

    rows = [
        BibleCharacter(character_id="char_antagonist", name="灰面", role_tier="antagonist"),
        BibleCharacter(character_id="char_key_partner", name="苏棠", role_tier="key_partner"),
        BibleCharacter(character_id="char_protagonist", name="陆鸣", role_tier="protagonist"),
        BibleCharacter(character_id="char_minor", name="小陈", role_tier="supporting"),
        BibleCharacter(character_id="char_antagonist_02", name="柳三娘", role_tier="antagonist"),
    ]

    ordered = [c.character_id for c in _reading_order("characters", rows)]

    assert ordered == [
        "char_protagonist",
        "char_key_partner",
        "char_antagonist",
        "char_antagonist_02",
        "char_minor",
    ]


def test_reading_order_leaves_other_modules_untouched():
    """只有人物有「重要性」维度；别给规则/场景凭空发明一套排序。"""
    from app.schemas.bible_v3 import BibleLocation
    from app.services.bible_store import _reading_order

    rows = [
        BibleLocation(location_id="loc_2", name="黑雾区"),
        BibleLocation(location_id="loc_1", name="钟楼"),
    ]

    assert _reading_order("locations", rows) is rows
