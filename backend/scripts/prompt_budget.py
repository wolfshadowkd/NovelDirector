#!/usr/bin/env python
"""提示词预算：量出每个节点的输入到底多长，以及被什么撑大的。

为什么需要它
------------
「瘦身 60%」如果没有基线，就只是一个说法。改完之后没人知道省了多少、有没有
把关键信息一起删掉。这个脚本用**固定夹具**渲染每个节点的真实提示词，按段
（system / user / 各输入块）报字符数与估算 token，并把结果写进 JSON 供对比。

用法：
    .venv/bin/python scripts/prompt_budget.py            # 打印表格
    .venv/bin/python scripts/prompt_budget.py --json     # 输出机器可读结果
    .venv/bin/python scripts/prompt_budget.py --baseline baseline.json   # 与基线对比

注意：token 数是**估算**（CJK 感知），真实值以服务端 `usage.prompt_tokens` 为准。
这个脚本的用途是横向比较与防回归，不是计费。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.prompt_format import estimate_tokens  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具：一份完整的、形状正确的上游数据。刻意做得「胖」——用最坏情况测预算，
# 平均情况只会更小。
# ---------------------------------------------------------------------------

KERNEL = {
    "logline": "陈屿在末世里找回被自己害死的好友，却发现救回她需要先害死另一个自己。",
    "genre": "末世悬疑",
    "protagonist": {"name": "陈屿", "age": 24, "flaw": "把责任全揽在自己身上"},
    "stakes": ["手表机制暴露即被追杀", "每回溯一次就遗忘一段关系"],
    "core_payoffs": ["第一次回溯成功", "发现自己遗忘的是苏晚"],
    "ending_direction": None,
    "creative_boundaries": {
        "must_preserve": ["手表机制的三条代价", "苏晚的米色围巾"],
        "must_avoid": ["超能力大战", "无代价的胜利"],
    },
    "open_questions": ["手表是谁做的", "为什么偏偏是十秒"],
    "reader_promise": "每个代价都要当场兑现",
}

BIBLE = {
    "characters": [
        {
            "character_id": "char_protagonist",
            "name": "陈屿",
            "gender": "男",
            "age": "24岁",
            "role_tier": "protagonist",
            "appearance": "深蓝夹克，右眼角一道细疤",
            "speech_style": "短句，克制，不说安慰的话",
            "interaction_chemistry": "对苏晚话多，对陌生人几乎不开口",
            "baseline_goal": "救回苏晚",
            "persona_tags": [],
            "current_goals": [],
        },
        {
            "character_id": "char_support_01",
            "name": "苏晚",
            "gender": "女",
            "age": "23岁",
            "role_tier": "key_partner",
            "appearance": "米色围巾，左手腕一道旧疤",
            "speech_style": "温和但坚定，习惯先问对方疼不疼",
            "interaction_chemistry": "会替陈屿把话说完",
            "baseline_goal": "让陈屿别再一个人扛",
        },
    ],
    "relationships": [
        {"character_ids": ["char_protagonist", "char_support_01"], "relation_type": "ally", "current_dynamic": "生死搭档"}
    ],
    "power_systems": [
        {
            "system_id": "ps_01",
            "name": "手表回溯",
            "category": "mechanism",
            "core_mechanic": "把意识送回十秒之前",
            # 下面三个是镜像字段，喂模型时会被 prune 掉
            "core_function": "把意识送回十秒之前",
            "hard_rules": ["不能连续使用", "每次回溯遗忘一段关系"],
            "limitations_and_costs": ["不能连续使用", "每次回溯遗忘一段关系"],
            "tier_system": [{"tier_name": "初阶", "description": "十秒"}],
            "tiers_or_stages": ["初阶"],
        }
    ],
    "factions": [
        {"faction_id": "fac_01", "name": "收容所", "doctrine": "秩序高于个体", "stance_and_goal": "秩序高于个体",
         "faction_type": "organization", "influence_scope": "三号避难所以北"}
    ],
    "locations": [
        {"location_id": "loc_01", "name": "三号避难所", "terrain_and_climate": "地下车库，潮湿",
         "strategic_value": "唯一有净水的地方", "features": "地下车库，潮湿；唯一有净水的地方",
         "location_type": "scene"}
    ],
    "mystery_registry": [
        {"mystery_id": "mys_01", "question": "手表是谁做的", "truth_summary": "陈屿自己做的，他忘了一次",
         "reveal_plan": "第 40 章揭示", "must_hide_until_reveal": ["制作者身份"]}
    ],
    "unresolved_items": [{"item": "苏晚死亡的具体原因", "importance": "high"}],
}

CONTRACT = {
    "rules": [
        {"rule_id": "r_01", "severity": "hard", "statement": "在 M3 事件提交前，不得让任何角色知道苏晚已死"},
        {"rule_id": "r_02", "severity": "soft", "statement": "每章至少一次可见的代价兑现"},
    ],
    "secrecy_guards": [{"mystery_id": "mys_01", "must_hide_items": ["制作者身份"]}],
    "timeline_guards": [
        {
            "guard_id": "tg_01",
            "unlocked": False,
            "applicable_phases": ["planning", "director", "narrator"],
            "event_description": "M3：一次危险中，苏晚为救陈屿牺牲",
            "blocking_rule": "在事件「M3：一次危险中，苏晚为救陈屿牺牲」正式发生并提交前，严禁将其结果或后继认知写入当前状态或正文。",
        }
    ],
    "style_and_tone_guard": {
        "tone_rules": ["冷硬克制", "不写抒情比喻"],
        "banned_jargon_or_cliches": ["仿佛", "宛如", "不禁"],
    },
}

OPENING = {
    "opening_conditions_version": "3.0",
    "variation_axis": "stage",
    "options": [
        {
            "option_id": "A",
            "label": "停电后的避难所",
            "stage": {"location": "三号避难所·配电间", "era": "末世", "local_rules": ["停电后不得点明火"]},
            "protagonist": {"position": "蹲在配电箱前", "condition": "手上全是机油", "holding": ["扳手"], "knows": ["备用电源只够一小时"]},
            "on_stage": [{"name": "苏晚", "position": "门口", "condition": "警觉", "holding": []}],
            "immediate_pressure": "黑雾正从通风口渗进来",
            "first_conflict": "要么现在修好电，要么所有人摸黑",
            "is_recommended": True,
            "scope": "本卡即 t=0 的全部事实；卡外的人、物、信息一律视为不存在或未发生。",
        }
    ],
    "chosen_option_id": "A",
    "confirmed": True,
}

GENESIS = {
    "state_id": "s_0",
    "character_states": [
        {"character_id": "char_protagonist", "status": "alive", "emotional_state": "麻木", "location_id": "loc_01"},
        {"character_id": "char_support_01", "status": "alive", "emotional_state": "警觉", "location_id": "loc_01"},
    ],
    "inventory_states": [{"item_name": "停摆的手表", "owner_character_id": "char_protagonist"}],
    # 后端确定性生成的 8 条清单：对"架构怎么搭"零信息量
    "initialization_manifest": [
        {"domain": f"domain_{i}", "status": "initialized"} for i in range(8)
    ],
}

ARCHITECTURE = {
    "story_spine": [{"spine_id": "spine_01", "summary": "找回苏晚", "depends_on": []}],
    "narrative_threads": [{"thread_id": "thread_01", "name": "救回好友", "goal": "复活苏晚"}],
    "character_arcs": [{"character_id": "char_protagonist", "stages": [{"stage_id": "arc_p_1", "change": "从自责到承担"}]}],
    "story_arcs": [{"arc_id": "arc_01", "volume_no": 1, "summary": "避难所崩塌"}],
    "world_escalation_clock": [{"step": 1, "event": "断电"}],
    "mystery_and_foreshadow_blueprint": {"mysteries": [{"mystery_id": "mys_01"}]},
    "ending_requirements": ["代价必须当场兑现"],
    "unresolved_decisions": [],
}

CHAPTER_BLUEPRINT = {
    "chapter_no": 1,
    "working_title": "第一章 空罐",
    "chapter_goal": "拿到能撑过今晚的食物",
    "entry_premise": "陈屿在废弃厨房清点余粮",
    "active_conflict_and_pressure": "外面有搜捕队，天亮前必须离开",
    "target_word_count": 2400,
    "estimated_turns": 3,
    "waypoints": [
        {"waypoint_id": "wp_1", "order": 1, "objective": "确认冷柜里还有什么"},
        {"waypoint_id": "wp_2", "order": 2, "objective": "找到能吃的东西"},
        {"waypoint_id": "wp_3", "order": 3, "objective": "避开搜捕队离开厨房"},
    ],
    "gravity_pull": {"advance_thread_ids": ["thread_01"]},
    "director_freedom_space": "怎么找、找的顺序",
    "exit_hook": {"hook_type": "cliffhanger", "hook_target": "应急灯只剩 40 分钟"},
    "chapter_type": "mixed",
}

RUNTIME_STATE = {
    "world_snapshot": {
        "active_location_id": "loc_01",
        "active_location_env": "地下车库，潮湿，弥漫柴油味",
        "character_states": {
            "char_protagonist": {"character_id": "char_protagonist", "name": "陈屿", "emotional_state": "警惕",
                                 "current_location_id": "loc_01", "arc_stage_id": "arc_p_1"},
        },
        "relationship_states": [{"character_ids": ["char_protagonist", "char_support_01"], "affinity": 80, "trust": 85}],
        "inventory_states": [{"item_name": "停摆的手表", "owner_character_id": "char_protagonist"}],
        "knowledge_states": {"char_protagonist": {"facts": [{"fact_key": "init_k_1"}, {"fact_key": "init_k_2"}]}},
    },
    "narrative_tracker": {
        "current_chapter_waypoints": [{"requirement_id": "wp_1", "description": "确认冷柜里还有什么", "fulfilled": False}],
        "committed_events": [{"chapter_no": 1, "summary": "他在厨房清点余粮"}],
    },
}

CHAPTER_TEXT = "他贴着门听了一会儿，走廊里没有脚步。" * 40


# ---------------------------------------------------------------------------
# 各节点的提示词渲染
# ---------------------------------------------------------------------------


def collect() -> dict[str, dict[str, object]]:
    """渲染每个节点的 system / user 提示词并计量。"""
    from app.services.architecture import (
        ARCHITECTURE_SYSTEM_PROMPT,
        _OUTPUT_SHAPE_TAIL,
        build_architecture_prompt,
    )
    from app.services.arc_blueprint import build_arc_blueprint_prompt
    from app.services.bible_pipeline import (
        BibleContext,
        blueprint_system_prompt,
        build_blueprint_prompt,
    )
    from app.services.chapter_strategy import (
        STRATEGY_SYSTEM_PROMPT,
        build_strategy_user_prompt,
        derive_anchor_pool,
    )
    from app.services.contract_constitution import CONTRACT_SYSTEM_PROMPT, build_contract_prompt
    from app.services.director_v3 import DIRECTOR_SYSTEM_PROMPT, build_director_user_prompt
    from app.services.genesis import GENESIS_SYSTEM_PROMPT, build_genesis_prompt
    from app.services.opening_conditions import OPENING_SYSTEM_PROMPT, build_opening_prompt
    from app.services.quality.gate import build_checklist_prompt
    from app.services.reviewer_v2 import REVIEWER_V3_SYSTEM_PROMPT

    out: dict[str, dict[str, object]] = {}

    def record(name: str, system: str, user: str) -> None:
        out[name] = {
            "system_chars": len(system),
            "user_chars": len(user),
            "system_tokens": estimate_tokens(system),
            "user_tokens": estimate_tokens(user),
            "total_tokens": estimate_tokens(system) + estimate_tokens(user),
            "user_head": user[:120].replace("\n", " ⏎ "),
        }

    def attempt(name: str, fn) -> None:
        """一个节点渲染失败不该让整张表消失——记下原因继续。"""
        try:
            system, user = fn()
            record(name, system or "", user or "")
        except Exception as exc:  # noqa: BLE001
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}

    # --- Bible（v3：骨架 phase 的 system + user）---
    bible_ctx = BibleContext(kernel=KERNEL, platform_id="qidian")
    record(
        "bible_blueprint",
        blueprint_system_prompt(),
        build_blueprint_prompt(bible_ctx),
    )

    # --- Opening Options（t=0 候选）---
    attempt(
        "opening",
        lambda: build_opening_prompt(kernel=KERNEL),
    )

    # --- Genesis ---
    attempt(
        "genesis",
        lambda: (
            GENESIS_SYSTEM_PROMPT,
            build_genesis_prompt(kernel=KERNEL, bible=BIBLE, opening_card=OPENING["options"][0])[1],
        ),
    )

    # --- Architecture ---
    record(
        "architecture",
        ARCHITECTURE_SYSTEM_PROMPT + _OUTPUT_SHAPE_TAIL,
        build_architecture_prompt(
            kernel=KERNEL, bible=BIBLE, contract=CONTRACT, opening=OPENING, genesis=GENESIS
        ),
    )

    # --- Blueprint ---
    attempt(
        "blueprint",
        lambda: build_arc_blueprint_prompt(
            kernel=KERNEL,
            bible=BIBLE,
            genesis=GENESIS,
            contract=CONTRACT,
            architecture=ARCHITECTURE,
            target_arc_id="arc_01",
        ),
    )

    # --- Contract ---
    record("contract", CONTRACT_SYSTEM_PROMPT, build_contract_prompt(kernel=KERNEL, bible=BIBLE))

    # --- Chapter strategy ---
    anchors = derive_anchor_pool(CHAPTER_BLUEPRINT, scene_budget=3)
    record(
        "strategy",
        STRATEGY_SYSTEM_PROMPT,
        build_strategy_user_prompt(
            chapter_no=1,
            blueprint=CHAPTER_BLUEPRINT,
            anchors=anchors,
            budget_low=2,
            budget_high=4,
            pressure_block="",
        ),
    )

    # --- Director ---
    record(
        "director",
        DIRECTOR_SYSTEM_PROMPT,
        build_director_user_prompt(
            chapter_no=1,
            chapter_title="第一章 空罐",
            current_turn=2,
            estimated_turns=3,
            chapter_blueprint=CHAPTER_BLUEPRINT,
            runtime_state=RUNTIME_STATE,
            contract=CONTRACT,
            bible=BIBLE,
        ),
    )

    # --- Reviewer ---
    record(
        "reviewer",
        REVIEWER_V3_SYSTEM_PROMPT,
        build_checklist_prompt(metrics_block="## 客观指标\n- 汉字 1791"),
    )

    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--baseline", type=str, default="", help="与基线 JSON 对比")
    args = ap.parse_args()

    data = collect()
    baseline: dict[str, dict] = {}
    if args.baseline and Path(args.baseline).exists():
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    header = f"{'节点':<14}{'system':>9}{'user':>9}{'合计':>9}"
    if baseline:
        header += f"{'基线':>9}{'变化':>9}"
    print(header)
    print("-" * len(header))
    for name, row in sorted(data.items(), key=lambda kv: -int(kv[1].get("total_tokens") or 0)):
        if "error" in row:
            print(f"{name:<14}  ERROR {row['error']}")
            continue
        line = f"{name:<14}{row['system_tokens']:>9}{row['user_tokens']:>9}{row['total_tokens']:>9}"
        base = baseline.get(name, {}).get("total_tokens")
        if baseline:
            if base:
                delta = (row["total_tokens"] - base) / base * 100
                line += f"{base:>9}{delta:>8.1f}%"
            else:
                line += f"{'-':>9}{'-':>9}"
        print(line)
    total = sum(int(r.get("total_tokens") or 0) for r in data.values())
    print("-" * len(header))
    print(f"{'合计':<14}{'':>9}{'':>9}{total:>9}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
