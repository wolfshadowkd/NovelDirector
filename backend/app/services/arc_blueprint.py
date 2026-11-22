"""Arc & Chapter Blueprint v3.0 服务层：单元剧情弧与章节路标规划。"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.core.schema_repair import align_dict_to_schema
from app.schemas.arc_blueprint import (
    ArcBlueprintV3,
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    ForeshadowOp,
    ForeshadowWindowSpec,
    GravityPull,
)
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.arc_blueprint")

ARC_PLANNER_SYSTEM_PROMPT = """你是商业网络小说系统的单元剧情弧与章节路标策划师（Arc & Chapter Blueprint Planner）。

## 任务
针对 Architecture 中指定的当前 Story Arc（例如 arc_01 开篇黄金单元），制定单元内各章的“路标式推演蓝图（Chapter Blueprint）”，为下游导演节点（Director）的互动分支推演与自动巡航提供清晰引力与边界。

## 核心原则（路标与自由度的黄金平衡）
1. 只定战略路标，不写死微观剧本：
   - 每章只规划 2~4 个必须踩到的关键路标（waypoints）和章末钩子方向（exit_hook），禁止按固定 Beat 编排逐拍台词或细碎微动作。
   - 必须明确标出 director_freedom_space（允许 Director 与作者共创发挥的具体维度，如破局手段、周旋策略、日常喜剧互动方式、临场反转细节等）。
2. 动态场景回合预算：
   - 取消僵化的固定 7 拍限制。根据本章事件密度估算合理的场景回合数（estimated_turns，范围 2~4 回合，每回合约 600~1000 字），确保全章自然落在平台目标字数区间（默认 2500 字）且文气连贯。
3. 绝对时间线隔离：
   - 首章第 1 个路标必须从 Genesis（t=0）或上一单元末尾状态自然起手。
   - Contract 中尚未解锁的 timeline_guards（开局未发生事件），必须在具体的某一章的某一个 waypoint 中通过 unlocks_timeline_guard 显式触发解锁，在此之前的章节与路标绝不允许使用该事件的结果。
4. 弧光、基调与伏笔落地：
   - 必须体现本 Arc 目标推进的 character_arc_stage，并在相关路标中落实风格/幽默调剂要求（tone_checkpoint）。
   - 严禁超越 Architecture 规定的当前谜题揭露层级（layer_01）。
   - 若引入需要跨章追踪的新具名人物或新场景，给予清晰语义 ID（如 char_xxx, loc_xxx），供后续 Bible Sync 建档。
5. 严禁透支后续剧情弧（Arc）且保证完整单元规划：
   - 本次蓝图仅为指定的 target_arc_id（黄金前三章开篇单元）编写章节规划，绝不允许提前兑现全书后续大高潮、终极大谜底或后续卷册的重大战役！
   - 必须完整规划出本单元的所有章节（黄金开篇单元 arc_01 至少规划 3 章，即第 1、2、3 章；严禁只输出 1 章应付！）。
6. 路标目标（objective）主谓清晰：
   - 必须包含明确的行为主体（人物真实姓名）与可感知的物理动作或情境推进（例如：“某角色利用环境中的障碍物摆脱追击，在危机彻底爆发前潜入安全区域”，而非主语缺失的“探查线索”或抽象套话）。
7. 思考与推演收敛硬约束（Thinking Directive）：
   - 聚焦路标与钩子设计：思考过程紧扣各章核心战略目标、章末钩子与推进边界，上限控制在 2000~3500 字以内，严禁脑内大段复述上游架构背景。
   - 严禁提前起草完整 JSON：严禁在思考过程中提前编写完整 JSON 蓝图草稿或伪代码；路标清晰即定案收敛并结束思考（输出 </think>），直接全力输出合法规范 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏或额外解释）：

{
  "blueprint_version": "3.0",
  "target_arc_id": "string（对应 Architecture.story_arcs.arc_id）",
  "volume_no": 1,
  "arc_summary": "string（本单元核心战略目标与情绪波峰概括）",
  "foreshadow_windows": [
    {
      "foreshadow_id": "string（引用 Architecture.foreshadow_blueprints）",
      "description": "string",
      "plant_by_chapter": 1,
      "no_reveal_before_chapter": 2,
      "close_by_chapter": null
    }
  ],
  "chapters": [
    {
      "chapter_no": 1,
      "working_title": "string（暂定商业网文章节名）",
      "chapter_goal": "string（本章单一核心叙事意图）",
      "entry_premise": "string（本章开篇承接的即时处境，首章须严格匹配 Genesis t=0）",
      "active_conflict_and_pressure": "string（本章驱动局势的主要对抗与外部时钟压力）",
      "target_word_count": 2500,
      "estimated_turns": 3,
      "involved_character_ids": ["string（本章预计出场的核心角色 ID）"],
      "waypoints": [
        {
          "waypoint_id": "wp_1_1",
          "order": 1,
          "objective": "string（25~50字，只写必须达成的状态位移或关键转折事件，不锁死具体实现手段）",
          "tone_checkpoint": "string | null（本路标需体现的风格/幽默反差/情绪张力提示）",
          "unlocks_timeline_guard": null,
          "foreshadow_op": null
        }
      ],
      "gravity_pull": {
        "advance_thread_ids": ["t1"],
        "target_character_arc_stage_id": "string | null（本章节推进到的人物弧光阶段ID）"
      },
      "director_freedom_space": "string（明确留给 Director 互动抉择与临场分支创意的自由空间）",
      "exit_hook": {
        "hook_type": "cliffhanger",
        "hook_target": "string（章末必须落定的悬念或期待感收敛方向）"
      }
    }
  ]
}
"""


def _json_block(value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return "{}"
        try:
            parsed = json.loads(value)
            return json.dumps(parsed, ensure_ascii=False, indent=2)
        except Exception:
            return value
    if hasattr(value, "model_dump"):
        return json.dumps(value.model_dump(mode="json"), ensure_ascii=False, indent=2)
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except Exception:
        return str(value)


def build_arc_blueprint_prompt(
    *,
    kernel: Any,
    bible: Any,
    genesis: Any,
    contract: Any,
    architecture: Any,
    target_arc_id: str = "arc_01",
    starting_state: Any = None,
    chapter_word_target: int = 2500,
) -> tuple[str, str]:
    suggested_turns = max(2, min(5, round(chapter_word_target / 800)))
    # 提取 target_arc
    story_arcs = []
    if isinstance(architecture, dict):
        story_arcs = architecture.get("story_arcs") or []
    elif hasattr(architecture, "story_arcs"):
        story_arcs = architecture.story_arcs or []

    target_arc = next((a for a in story_arcs if (a.get("arc_id") if isinstance(a, dict) else getattr(a, "arc_id", None)) == target_arc_id), None)
    if not target_arc:
        target_arc = {
            "arc_id": target_arc_id,
            "volume_no": 1,
            "arc_name": "黄金前三章开篇单元",
            "estimated_chapter_range": "1-3",
            "arc_goal": "迅速展现核心世界危机与金手指机制，建立生存紧迫感",
            "central_tension": "有限资源/时间下的生死抉择",
            "target_character_arc_stages": ["arc_p_1"],
            "tone_and_relief_beat": "严峻危机中穿插黑色幽默或人性暖色，释放紧张",
            "exit_state_shift": "主角确立首个阶段生存目标，建立核心盟友信任",
        }

    # 提取上游字段
    p_fit = (kernel or {}).get("commercial_positioning", {}).get("platform_fit", "番茄/起点双平台")
    n_tone = (kernel or {}).get("story_identity", {}).get("narrative_tone", "商业悬疑")
    t_exec = (kernel or {}).get("story_identity", {}).get("tone_execution", "快节奏，高压迫感，适度反差")

    power_sys = (bible or {}).get("power_systems", [])
    key_items = (bible or {}).get("key_items", [])
    chars = (bible or {}).get("characters", [])
    char_arcs = (architecture or {}).get("character_arcs", [])
    threads = (architecture or {}).get("narrative_threads", [])
    mf_blueprint = (architecture or {}).get("mystery_and_foreshadow_blueprint", {})
    world_clock = (architecture or {}).get("world_escalation_clock", [])

    timeline_guards = (contract or {}).get("timeline_guards", [])
    secrecy_guards = (contract or {}).get("secrecy_guards", [])
    must_avoid = (contract or {}).get("must_avoid", [])
    style_guard = (contract or {}).get("style_and_tone_guard", {})

    state_payload = starting_state or genesis

    user_text = f"""## 本次规划目标单元
<target_arc>
{_json_block(target_arc)}
</target_arc>

## 上游核心依据
- 单章目标字数：约 {chapter_word_target} 字（单章 estimated_turns 建议规划为 {suggested_turns} 回合）
- 平台与基调：{p_fit} | {n_tone}
- 基调落地要求：{t_exec}
- 机制与道具：{_json_block(power_sys)} | {_json_block(key_items)}
- 人物与弧光基准：{_json_block(chars)} | {_json_block(char_arcs)}
- 叙事线与伏笔蓝图：{_json_block(threads)} | {_json_block(mf_blueprint)}
- 外部压力时钟：{_json_block(world_clock)}

## 当前世界初始/前置状态
<starting_state>
{_json_block(state_payload)}
</starting_state>

## 基线契约红线（必须严格遵守）
- 时间线禁区（未解锁前严禁使用其结果）：{_json_block(timeline_guards)}
- 谜题保密区：{_json_block(secrecy_guards)}
- 禁止事项与文风护栏：{_json_block(must_avoid)} | {_json_block(style_guard)}

请生成该 Story Arc 的章节路标蓝图 JSON。"""

    return ARC_PLANNER_SYSTEM_PROMPT, user_text


def _fallback_blueprint(target_arc_id: str, bible: Any) -> ArcBlueprintV3:
    """确定性兜底生成 3 章路标蓝图。"""
    chars = (bible or {}).get("characters", []) or []
    c1 = chars[0].get("character_id", "c_protagonist") if chars else "c_protagonist"
    c2 = chars[1].get("character_id", "c_partner") if len(chars) > 1 else c1

    return ArcBlueprintV3(
        blueprint_version="3.0",
        lifecycle_status="draft",
        target_arc_id=target_arc_id,
        volume_no=1,
        arc_summary="确立开篇危机，激发金手指机制并初次破局。",
        foreshadow_windows=[
            ForeshadowWindowSpec(
                foreshadow_id="f1",
                description="怀表指针轻微逆转的异象",
                plant_by_chapter=1,
                no_reveal_before_chapter=2,
                close_by_chapter=3,
            )
        ],
        chapters=[
            ChapterBlueprint(
                chapter_no=1,
                working_title="异常指针与丧钟",
                chapter_goal="确立生存倒计时危机，初次遭遇外在威胁。",
                entry_premise="主角身处据点，警报拉响，异象初显。",
                active_conflict_and_pressure="外部异种或危机逼近，避难所防御告急。",
                target_word_count=2500,
                estimated_turns=3,
                involved_character_ids=[c1, c2],
                waypoints=[
                    ChapterWaypoint(
                        waypoint_id="wp_1_1",
                        order=1,
                        objective="确认外在危机突袭，据点陷入第一波混乱",
                        tone_checkpoint="紧张压迫与冷硬写实",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_1_2",
                        order=2,
                        objective="主角在混乱中察觉核心道具的未知异动",
                        tone_checkpoint="屏息凝神的悬疑感",
                        foreshadow_op=ForeshadowOp(
                            foreshadow_id="f1",
                            action="plant",
                            note="主角手腕上的怀表指针停顿了半秒",
                        ),
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_1_3",
                        order=3,
                        objective="危机突破防线，主角被迫做出第一步险招抉择",
                        tone_checkpoint="生死一线爆发力",
                    ),
                ],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="如何利用据点内日常工具临机破局，与同伴的即时互动口癖与细节反应。",
                exit_hook=ExitHookSpec(
                    hook_type="cliffhanger",
                    hook_target="危机直扑面门，指针逆转机制初次被动触发瞬间。",
                ),
            ),
            ChapterBlueprint(
                chapter_no=2,
                working_title="时间的倒影",
                chapter_goal="验证机制运作规则与初次循环代价。",
                entry_premise="从上一刻的惊险节点回溯归来，冷汗未干。",
                active_conflict_and_pressure="信息已知但时间有限，必须在相同危机降临前逆转走势。",
                target_word_count=2500,
                estimated_turns=3,
                involved_character_ids=[c1, c2],
                waypoints=[
                    ChapterWaypoint(
                        waypoint_id="wp_2_1",
                        order=1,
                        objective="主角确认自身知晓未来，同伴对危机一无所知",
                        tone_checkpoint="认知错位带来的微反差与紧迫",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_2_2",
                        order=2,
                        objective="利用前次失败信息，规避必死陷阱并拿到关键物资",
                        tone_checkpoint="策略执行的冷静快感",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_2_3",
                        order=3,
                        objective="突发意外变量打乱计划，揭示单次循环的不可预见性",
                        tone_checkpoint="局势再度恶化",
                    ),
                ],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="主角说服同伴的口才策略，如何隐藏自身知情者身份的周旋方式。",
                exit_hook=ExitHookSpec(
                    hook_type="reversal_reveal",
                    hook_target="发现避难所内部隐藏的另一重人为危机线索。",
                ),
            ),
            ChapterBlueprint(
                chapter_no=3,
                working_title="破局与第一道裂痕",
                chapter_goal="合力突破眼前第一死局，留下更深的势力谜题。",
                entry_premise="带领小队向安全区突围的关键决断时刻。",
                active_conflict_and_pressure="变异源头阻断生路，后方防线彻底崩塌。",
                target_word_count=2500,
                estimated_turns=3,
                involved_character_ids=[c1, c2],
                waypoints=[
                    ChapterWaypoint(
                        waypoint_id="wp_3_1",
                        order=1,
                        objective="合力击穿围困节点，付出轻微代价突围成功",
                        tone_checkpoint="并肩战斗的信赖感建立",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_3_2",
                        order=2,
                        objective="安全撤入次级隐蔽点，清点伤亡与物资",
                        tone_checkpoint="劫后余生的情绪释放",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_3_3",
                        order=3,
                        objective="在残骸或线索中发现外部势力介入的核心证据",
                        tone_checkpoint="世界观揭开冰山一角",
                    ),
                ],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="突围时的具体战术走位，章末两人的分歧讨论与幽默调剂。",
                exit_hook=ExitHookSpec(
                    hook_type="anticipation",
                    hook_target="远方广播或无线电中传来指向下一安全区的神秘信标。",
                ),
            ),
        ],
    )


async def generate_arc_blueprint_v3(
    session: AsyncSession,
    *,
    kernel: Any,
    bible: Any,
    genesis: Any,
    contract: Any,
    architecture: Any,
    target_arc_id: str = "arc_01",
    chapter_word_target: int = 2500,
    user_id: str | None = None,
    starting_state: Any = None,
) -> ArcBlueprintV3:
    """生成单元剧情弧与章节路标蓝图 (Arc & Chapter Blueprint v3.0)。"""
    system_prompt, user_prompt = build_arc_blueprint_prompt(
        kernel=kernel,
        bible=bible,
        genesis=genesis,
        contract=contract,
        architecture=architecture,
        target_arc_id=target_arc_id,
        starting_state=starting_state,
        chapter_word_target=chapter_word_target,
    )

    response: GatewayResponse | None = await model_gateway.chat_completion(
        node="onboarding",
        task_name="制定单元剧情弧与章节路标蓝图 (Blueprint v3.0)",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        session=session,
        user_id=user_id,
        prompt_template="arc_blueprint_v3",
        prompt_version="v3.0",
        temperature=0.7,
        max_tokens=16384,
        response_format={"type": "json_object"},
        schema_validator=ArcBlueprintV3,
    )
    if response and response.parsed_json:
        bp_obj = None
        if isinstance(response.parsed_json, ArcBlueprintV3):
            bp_obj = response.parsed_json
        else:
            try:
                bp_obj = ArcBlueprintV3.model_validate(response.parsed_json)
            except Exception:
                repaired, _ = align_dict_to_schema(response.parsed_json, ArcBlueprintV3)
                try:
                    bp_obj = ArcBlueprintV3.model_validate(repaired)
                except Exception as val_err:
                    raise HardValidationFailed(f"分章蓝图结构校验失败: {val_err}") from val_err

        if bp_obj:
            if target_arc_id == "arc_01" and len(bp_obj.chapters) < 3 and response.provider != "fake":
                raise HardValidationFailed(
                    f"分章蓝图: 黄金开篇单元 (arc_01) 规划章数不足（当前仅生成 {len(bp_obj.chapters)} 章，至少需要出满前 3 章），请点击重新生成"
                )
            return bp_obj

    # 仅离线测试模式允许测试桩
    if response and response.provider == "fake":
        return _fallback_blueprint(target_arc_id, bible)

    raise HardValidationFailed("分章蓝图: 模型未返回有效剧情蓝图结构，请点击重试")
