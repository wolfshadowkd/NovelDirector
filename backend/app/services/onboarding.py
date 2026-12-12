from __future__ import annotations

import json
import logging
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import (
    LegacyOnboardingBibleResponse,
    OnboardingCompleteRequest,
)
from app.services import architecture as architecture_service
from app.services import bible_store, craft, length
from app.services import contract as contract_service
from app.services import contract_document as contract_document_service
from app.services import genesis as genesis_service
from app.services import kernel as kernel_service
from app.services import opening_conditions as opening_conditions_service
from app.services import projects as project_service
from app.services import runtime as runtime_service
from app.services.character_roles import normalize_character_role
from app.services.common import (
    ambient_transaction,
    clip_text,
    json_dumps,
    transaction,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.platform_rules import platform_writing_preference

logger = logging.getLogger("noveldirector.onboarding")


def _is_simulated(res: GatewayResponse) -> bool:
    """`provider=fake` 不是「模型答坏了」，而是根本没有模型——离线演示与测试专用。

    只有这一种情况允许拿手写模板顶上。真实 provider 答坏了必须让作者重试：
    否则作者会以为自己看到的是模型方案，而那些句子是我们写的。
    """
    return res.provider == "fake"


def _payload(res: GatewayResponse, key: str) -> dict[str, Any] | None:
    """取出可用的 JSON 载荷：必须是 dict 且带 `key`，否则当作没给。

    容错支持：若模型将单对象包裹在列表内（例如 `[{...}]`），自动解包取出
    包含目标 key 的字典，避免因外层多了一对中括号导致优质方案被直接误杀。
    """
    data = res.parsed_json
    if isinstance(data, dict) and key in data:
        return data
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and key in item:
                return item
    return None


def _model_output_error(
    label: str, problems: list[str] | None = None
) -> HardValidationFailed:
    """模型没给出可用结果时的统一出口：422 + 让作者重试，绝不换模板。"""
    detail = "；".join(problems[:3]) if problems else "返回内容不是合法 JSON，或缺少必需字段"
    return HardValidationFailed(
        f"模型没有给出可用的{label}（{detail}）。请重试一次；这次没有写入任何数据。",
        details={"label": label, "problems": list(problems or [])},
    )


ModelT = TypeVar("ModelT", bound=BaseModel)


def _validated(
    model: type[ModelT], data: Any, *, label: str
) -> ModelT:
    """把模型返回的 dict 收进契约模型；形状不对时给 422，而不是 500。

    裸 `Model(**data)` 在模型少给一个字段时抛的是 pydantic ValidationError，
    落到全局 handler 就是 500「服务内部错误」——作者等了十几秒，只拿到一句看不懂
    的话，也分不清该重试还是该改输入。线上真实发生过（字段写错了层级）。

    这一步什么都没写库，属于「可以失败但必须说清楚」，所以用 422 + 缺失清单。
    """
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        missing = [
            ".".join(str(part) for part in err["loc"]) or "(root)"
            for err in exc.errors()
        ]
        logger.warning(
            "onboarding: %s payload failed validation, missing=%s keys=%s",
            label,
            missing,
            sorted(data) if isinstance(data, dict) else type(data).__name__,
        )
        raise HardValidationFailed(
            f"模型返回的{label}不完整（缺少 "
            + "、".join(missing)
            + "），请重试一次；这次没有写入任何数据。",
            details={"missing_fields": missing, "label": label},
        ) from exc


async def _commit_usage(session: AsyncSession | None) -> None:
    """把 `usage_records` 那一行落盘。

    路由的 `get_session` 不 commit，关闭时未提交的写入会被回滚 —— 开书向导
    这几个调用以前因此完全没记账（成本看板永远是 0）。
    """
    if session is None:
        return
    try:
        await session.commit()
    except Exception:  # noqa: BLE001 - 记账失败不能拖垮主流程
        await session.rollback()


#: 自带「力量阶梯」的题材。其余题材（末世/时间循环/悬疑/都市/言情…）本来没有
#: 修炼境界，但骨架里的「境界/阶位」措辞会逼模型凭空造一条修仙阶梯出来。
_LADDER_GENRES = {"xianxia", "xuanhuan", "game", "infinite_flow", "hot_blooded"}

#: 曾经写进骨架的「示例值」。模型把结构示例当正文逐字照抄，一本末世书的配角
#: 因此写着「摆脱家族联姻操控」「吞并主角所属产业以换取晋升丹药」。骨架已改成
#: 占位符，这份清单留作生成后的回声检测 —— 谁再把示例值写回 prompt 都会被拦下。
_BIBLE_ECHO_MARKERS = (
    "苏青青",
    "赵崇山",
    "林舟",
    "沈月清",
    "摆脱家族联姻操控",
    "吞并主角所属产业以换取晋升丹药",
)

#: 非阶梯题材里不该出现的修仙语域。命中即视为题材错配（`power_system` 专用）。
_CULTIVATION_WORDS = (
    "境界", "灵脉", "灵气", "灵根", "灵晶", "宗门", "丹药", "淬体",
    "筑基", "金丹", "元婴", "渡劫", "飞升", "灵石", "道侣", "仙尊", "功法",
)


def _power_system_guidance(genre_primary: str) -> str:
    """按题材给出力量体系的写法要求（FR-ONB 世界观生成）。

    这条分支是本次修复的核心：`time_loop` / `apocalypse` 这类题材不该有等级
    阶梯，但旧骨架强制「第1-5阶」，模型只能编一个 —— 于是末世书长出了
    「灵枢境界·感知期/淬体期/灵力期」。
    """
    if genre_primary in _LADDER_GENRES:
        return (
            "本题材自带力量阶梯：给 4-6 个由低到高的层级，层级名称必须用本书世界"
            "自己的术语，不用别处的通用叫法；每级必须写清「能做什么、不能做什么」，"
            "最高层要留下明确的能力天花板。"
        )
    return (
        "本题材**没有修炼等级**，严禁把其他题材的层级体系搬进来（不得编造阶位、"
        "段位或等级阶梯）。power_system.name 写这本书真正的「力量来源/能力规则」名称"
        "（用本书自己的设定词命名），description 写清触发条件、代价与硬上限；"
        "levels 给 3-4 个「规则层级」——指能力随剧情解锁的阶段性变化，不是外部题材的"
        "等级阶梯；禁止出现本书世界观之外的层级术语。"
    )


def _bible_problems(data: dict[str, Any], genre_primary: str) -> list[str]:
    """生成结果的自检清单。空列表 = 干净；非空 = 需要定向重试。

    只做确定性的字符串判定（不调模型），因此可复现、可写测试。
    """
    problems: list[str] = []
    blob = json_dumps(data)
    for marker in _BIBLE_ECHO_MARKERS:
        if marker in blob:
            problems.append(f"出现了模板示例值「{marker}」，必须换成这本书自己的设定")

    for c in data.get("characters") or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name or "<" in name or "占位" in name or "名称" in name:
            problems.append(f"角色姓名仍是占位符「{name}」，必须给出具体姓名")

    ps = data.get("power_system") or {}
    if isinstance(ps, dict) and genre_primary not in _LADDER_GENRES:
        text_blob = " ".join(str(ps.get(k) or "") for k in ("name", "description"))
        text_blob += " ".join(
            str((lvl or {}).get("name") or "") for lvl in (ps.get("levels") or []) if isinstance(lvl, dict)
        )
        hits = [w for w in _CULTIVATION_WORDS if w in text_blob]
        if hits:
            problems.append(
                f"本题材（{genre_primary}）出现了不属于它的层级术语：{'、'.join(hits)}；"
                "请改用本书世界观里的力量来源与代价（不要搬用别处的等级体系）"
            )
    return problems


async def _bible_attempt(
    messages: list[dict[str, str]],
    *,
    session: AsyncSession | None = None,
    user_id: str | None = None,
) -> GatewayResponse:
    res = await model_gateway.chat_completion(
        node="onboarding",
        task_name="提取世界设定 (Bible)",
        messages=messages,
        session=session,
        user_id=user_id,
        prompt_template="onboarding_bible",
        prompt_version="v2",
        temperature=0.7,
        max_tokens=16384,
        response_format={"type": "json_object"},
    )
    await _commit_usage(session)
    return res


def _fallback_bible(genre_primary: str, protagonist_name: str | None) -> LegacyOnboardingBibleResponse:
    """模型不可用时的兜底。

    兜底也必须与题材匹配：旧版本在这里写死修仙模板，一本末世书在 JSON 解析失败
    时会直接拿到「青云宗 / 灵脉序列」，比生成失败更糟。
    """
    pname = protagonist_name or "主角"

    if genre_primary in _LADDER_GENRES:
        return LegacyOnboardingBibleResponse(
            power_system={
                "name": "灵脉序列",
                "description": "人体蕴含九道灵脉，开启灵脉可驾驭不同天地法则。",
                "levels": [
                    {"level": 1, "name": "开脉期", "feature": "洗髓伐脉，感知微弱灵能"},
                    {"level": 2, "name": "凝气期", "feature": "灵气外放，可御器攻伐"},
                    {"level": 3, "name": "化晶期", "feature": "真元凝晶，御空飞行，寿增百载"},
                    {"level": 4, "name": "神藏期", "feature": "开辟体内神藏洞天，掌握领域初型"},
                ],
            },
            factions=[
                {"name": "青云宗底层工坊", "stance": "中立", "motto": "弱肉强食，杂役唯有苟活"},
                {"name": "外门执法堂", "stance": "敌对", "motto": "顺我者昌，逆我者亡"},
                {"name": "黑市潜龙阁", "stance": "中立交易", "motto": "只认灵石，不问出身"},
            ],
            characters=[
                {
                    "name": pname,
                    "role": "protagonist",
                    "core_desire": "彻底掌控自身命运，踏平欺压者",
                    "core_fear": "金手指秘密外泄遭大能夺舍",
                    "flaw": "不习惯轻易信任他人",
                    "traits": ["冷静沉稳", "谋定而后动"],
                    "speech_style": "字字珠玑，语气平静却威慑力极强",
                    "initial_level": 1,
                },
                {
                    "name": "沈氏遗孤",
                    "role": "deuteragonist",
                    "core_desire": "查清生母陨落冤情",
                    "core_fear": "家族内斗波及无辜挚友",
                    "flaw": "偶有心软留情",
                    "traits": ["冰雪聪明", "外冷内热"],
                    "speech_style": "声音清冷，就事论事",
                    "initial_level": 1,
                },
                {
                    "name": "执法堂执事",
                    "role": "antagonist",
                    "core_desire": "榨干主角身上的隐秘资源献祭给老祖",
                    "core_fear": "当众颜面扫地",
                    "flaw": "刚愎自用，低估杂役的狠劲",
                    "traits": ["阴险狡诈", "欺软怕硬"],
                    "speech_style": "尖酸刻薄，习惯以权压人",
                    "initial_level": 2,
                },
            ],
            hidden_truth="宗门守护三千年的镇魔神钟内部早已被域外天魔寄生，所谓飞升老祖实为天魔养料。",
            world_rules=[
                {"rule_type": "bloodline_boundary", "description": "血脉壁垒坚固，平民极难翻身"},
                {"rule_type": "contract_seal", "description": "神魂誓约若违背必遭雷劫"},
            ],
        )

    if genre_primary in {"time_loop", "apocalypse", "suspense", "scifi"}:
        return LegacyOnboardingBibleResponse(
            power_system={
                "name": "读档规则（时间回溯）",
                "description": (
                    "触发条件：握紧信物并在心中锁定一个已亲历的节点；代价：每次回溯"
                    "消耗「精神熵」，熵值过高会幻觉、失忆乃至肉体崩解；硬上限：回溯"
                    "只能改变过程，不能取消「既定死亡」，除非解开世界规则的底层条件。"
                ),
                "levels": [
                    {"level": 1, "name": "单点回退", "feature": "只能回到最近一次死亡前数分钟，保留全部记忆"},
                    {"level": 2, "name": "锚点回退", "feature": "可自选一个已亲历的节点，但每章仅一次"},
                    {"level": 3, "name": "残影读取", "feature": "能看见上一轮自己的行动残影，代价是熵值翻倍"},
                    {"level": 4, "name": "规则改写", "feature": "可改动「既定死亡」的一个前提条件，需付出不可逆的记忆"},
                ],
            },
            factions=[
                {"name": "幸存者营地", "stance": "主角所在", "motto": "先活下去，再谈真相", "strength": "唯一成建制的补给点"},
                {"name": "黑市武装", "stance": "敌对", "motto": "物资即权力", "strength": "垄断净水与弹药"},
                {"name": "观测者残党", "stance": "神秘", "motto": "记录，但不干涉", "strength": "掌握部分规则漏洞"},
            ],
            characters=[
                {
                    "name": pname,
                    "role": "protagonist",
                    "core_desire": "救回为自己而死的那个人",
                    "core_fear": "回溯到麻木，最后连对方的脸都想不起来",
                    "flaw": "把所有人当可回滚的变量，不肯承认有些代价不可逆",
                    "traits": ["执拗", "算得清", "嘴上不饶人"],
                    "speech_style": "短句，先给结论再解释",
                    "initial_level": 1,
                },
                {
                    "name": "故去的好友",
                    "role": "deuteragonist",
                    "core_desire": "（生前）把主角送出城，别让他回头",
                    "core_fear": "自己的死毫无意义",
                    "flaw": "习惯替别人做决定",
                    "traits": ["仗义", "嘴硬心软"],
                    "speech_style": "粗声粗气，越是关心越像在骂人",
                    "initial_level": 1,
                },
                {
                    "name": "黑市头目",
                    "role": "antagonist",
                    "core_desire": "独占主角身上的回溯能力",
                    "core_fear": "被一个「死过一百次的人」拖下水",
                    "flaw": "只信筹码，不信人",
                    "traits": ["精于算计", "翻脸极快"],
                    "speech_style": "永远先谈价",
                    "initial_level": 2,
                },
            ],
            hidden_truth="末世不是天灾，而是一场持续运行的筛选实验；每一次回溯都被记录，主角以为的「机会」其实是实验方在采样。",
            world_rules=[
                {"rule_type": "power_conservation", "description": "回溯不创造资源，只搬运；被搬运的代价最终由主角的身体支付"},
                {"rule_type": "death_consequence", "description": "「既定死亡」不可取消，只能替换承担者"},
            ],
        )

    return LegacyOnboardingBibleResponse(
        power_system={
            "name": "本题材无等级体系",
            "description": "本书的力量来自资源、信息与关系网，而不是可量化的修为层级。",
            "levels": [],
        },
        factions=[
            {"name": "主角所在阵营", "stance": "主角所在", "motto": "按本书题材填写", "strength": "信息与信任"},
            {"name": "对立阵营", "stance": "敌对", "motto": "按本书题材填写", "strength": "资源与权力"},
            {"name": "第三势力", "stance": "中立", "motto": "按本书题材填写", "strength": "规则解释权"},
        ],
        characters=[
            {
                "name": pname,
                "role": "protagonist",
                "core_desire": "按创意核心填写主角真正想要的东西",
                "core_fear": "按创意核心填写主角最怕失去的东西",
                "flaw": "按创意核心填写主角的执念",
                "traits": ["克制", "有分寸"],
                "speech_style": "按人物身份填写",
                "initial_level": 1,
            },
            {
                "name": "关键配角",
                "role": "deuteragonist",
                "core_desire": "按创意核心填写",
                "core_fear": "按创意核心填写",
                "flaw": "按创意核心填写",
                "traits": ["敏锐", "重情义"],
                "speech_style": "按人物身份填写",
                "initial_level": 1,
            },
            {
                "name": "主要对手",
                "role": "antagonist",
                "core_desire": "按创意核心填写",
                "core_fear": "按创意核心填写",
                "flaw": "按创意核心填写",
                "traits": ["冷静", "不留余地"],
                "speech_style": "按人物身份填写",
                "initial_level": 1,
            },
        ],
        hidden_truth="按创意核心填写世界底层的秘密（模型不可用时的占位，需作者补全）。",
        world_rules=[
            {"rule_type": "power_conservation", "description": "按本书设定填写"},
            {"rule_type": "death_consequence", "description": "按本书设定填写"},
        ],
    )


async def generate_world_bible(
    session: AsyncSession,
    title: str,
    seed_idea: str,
    genre_primary: str,
    platform_id: str,
    golden_finger: dict[str, Any] | None = None,
    protagonist_name: str | None = None,
    *,
    kernel: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> LegacyOnboardingBibleResponse:
    """建圣经。**输入是第 2 步的内核**（文档 §4.1 第 3 步）。

    早先这里是「先有设定再倒推内核」，于是内核只能复述设定，设定又没人约束——
    两头都能改，谁也不是权威。现在内核先定，圣经按内核长出来：设定与身份冲突时，
    该改的是设定。
    """
    kernel = kernel or {}
    kernel, _ = kernel_service.normalize_kernel(kernel)
    kernel_block = ""
    if kernel_service.is_filled(kernel):
        def show(*path: str) -> str:
            node: Any = kernel
            for key in path:
                if not isinstance(node, dict):
                    return "未定"
                node = node.get(key)
            value = str(node or "").strip()
            return value or "未定"

        identity = kernel.get("story_identity") or {}
        promise = kernel.get("reader_promise") or {}
        lines = [
            f"- 一句话前提：{show('story_premise')}",
            f"- 核心矛盾：{show('central_conflict')}",
            f"- 悬念问题：{show('dramatic_question')}",
            f"- 主角：{show('protagonist_core', 'role')}",
            f"- 主角目标：{show('protagonist_core', 'primary_goal')}",
            f"- 主角动机：{show('protagonist_core', 'core_motivation')}",
            f"- 主角代价：{show('protagonist_core', 'stakes')}",
            f"- 核心机制：{show('narrative_engine', 'core_mechanism')}",
            f"- 推进机制：{show('narrative_engine', 'progression_mechanism')}",
            f"- 升级机制：{show('narrative_engine', 'escalation_mechanism')}",
            f"- 核心体验：{show('reader_promise', 'core_experience')}",
        ]
        emo = show('reader_promise', 'emotional_experience')
        if emo == "未定":
            emo = show('reader_promise', 'emotional_arc')
        if emo != "未定":
            lines.append(f"- 情感体验：{emo}")

        raw_payoffs = kernel.get("core_payoffs") or promise.get("core_payoffs") or []
        payoffs = [
            item["payoff"]
            for item in raw_payoffs
            if isinstance(item, dict) and item.get("payoff")
        ]
        if payoffs:
            lines.append(f"- 必须兑现的回报：{'、'.join(payoffs)}")
        if identity.get("primary_genre"):
            lines.append(f"- 主要题材：{identity['primary_genre']}")
        if identity.get("narrative_tone"):
            lines.append(f"- 叙事基调：{'、'.join(identity['narrative_tone'])}")
        if identity.get("narrative_mechanisms"):
            lines.append(f"- 叙事机制：{'、'.join(identity['narrative_mechanisms'])}")
        if identity.get("title"):
            lines.append(f"- 暂定书名：{identity['title']}")
        positioning = kernel.get("commercial_positioning") or {}
        if positioning.get("target_audience"):
            lines.append(f"- 目标读者：{positioning['target_audience']}")
        if positioning.get("selling_points"):
            lines.append(f"- 商业卖点：{'、'.join(positioning['selling_points'])}")
        if kernel.get("resolution_direction"):
            lines.append(f"- 解决方向：{kernel['resolution_direction']}")
        if kernel.get("ending_direction"):
            lines.append(
                "- 结局方向（当前倾向，非死命令：最终由作者与读者决定，不要把它当成必须兑现的硬约束）："
                f"{kernel['ending_direction']}"
            )
        kernel_block = (
            "\n【Kernel 约束（第 2 步已定，设定必须服从它，不许另起一个故事）】\n"
            + "\n".join(lines)
            + "\n"
        )
    platform_pref = platform_writing_preference(platform_id)
    prompt = f"""请为网络小说《{title}》构建世界观设定集（World Bible）和核心人物档案：

基本信息：
- 题材：{genre_primary}
- 平台：{platform_id}
- 平台写作倾向（硬性偏好）：{platform_pref}
- 创意核心：{seed_idea}
- 核心机制：{json_dumps(golden_finger) if golden_finger else '自定'}
- 主角预设名：{protagonist_name or '主角'}
{kernel_block}
【硬性要求，违反任何一条都算失败】
1. 下面的 JSON 只是**字段结构**。所有尖括号 <...> 都是占位符，必须替换成这本书
   的具体内容，禁止把占位符或其中的说明文字原样输出。
2. 所有角色都必须从「创意核心」里长出来。创意核心中出现过的人物必须出现在
   characters 里，其 core_desire / core_fear 必须与创意核心直接相关。
3. 角色姓名必须是这本书自己的具体姓名，不得使用占位名或任何通用网文姓名；也不得
   把与本题材无关的外部设定（属于别种题材的势力、关系或道具）塞进来。
4. power_system 必须与题材匹配：{_power_system_guidance(genre_primary)}
5. hidden_truth 与 power_system 不得互相矛盾：若真相与表面规则相反，体系就不能
   只是一条单向的升级阶梯。
6. 全部字段用中文；专有名词不要夹英文括注。

请输出合法 JSON，结构如下：
{{
  "power_system": {{
    "name": "<本书力量/能力规则的名称，用本题材词汇>",
    "description": "<力量从哪来、触发条件、代价、硬上限>",
    "levels": [
      {{"level": 1, "name": "<第1层级名称>", "feature": "<这一层能做什么、不能做什么>"}},
      {{"level": 2, "name": "<第2层级名称>", "feature": "<这一层能做什么、不能做什么>"}},
      {{"level": 3, "name": "<第3层级名称>", "feature": "<这一层能做什么、不能做什么>"}},
      {{"level": 4, "name": "<第4层级名称>", "feature": "<这一层能做什么、不能做什么>"}}
    ]
  }},
  "factions": [
    {{"name": "<势力1名称>", "stance": "主角所在/中立", "motto": "<该势力的利益诉求>", "strength": "<核心底蕴>"}},
    {{"name": "<势力2名称>", "stance": "敌对/压制者", "motto": "<该势力的利益诉求>", "strength": "<核心底蕴>"}},
    {{"name": "<势力3名称>", "stance": "神秘/第三势力", "motto": "<该势力的利益诉求>", "strength": "<核心底蕴>"}}
  ],
  "characters": [
    {{
      "name": "{protagonist_name or '主角'}",
      "role": "protagonist",
      "core_desire": "<主角最想要的东西，必须来自创意核心>",
      "core_fear": "<主角最怕失去的东西>",
      "flaw": "<性格弱点或执念>",
      "traits": ["<性格词1>", "<性格词2>", "<性格词3>"],
      "speech_style": "<说话方式，要能与其他角色区分>",
      "initial_level": 1
    }},
    {{
      "name": "<配角姓名：优先取创意核心里已出现的人物，不另起无关的新名字>",
      "role": "deuteragonist",
      "core_desire": "<这个角色自己的目标，不能照抄主角的>",
      "core_fear": "<这个角色最怕的事>",
      "flaw": "<性格弱点或执念>",
      "traits": ["<性格词1>", "<性格词2>"],
      "speech_style": "<说话方式>",
      "initial_level": 1
    }},
    {{
      "name": "<反派姓名>",
      "role": "antagonist",
      "core_desire": "<反派想从主角或这个世界拿走什么>",
      "core_fear": "<反派最怕失去的东西>",
      "flaw": "<反派的致命弱点>",
      "traits": ["<性格词1>", "<性格词2>"],
      "speech_style": "<说话方式>",
      "initial_level": 1
    }}
  ],
  "hidden_truth": "<世界底层的秘密，必须能解释创意核心里的反常现象>",
  "world_rules": [
    {{"rule_type": "power_conservation", "description": "力量来源守恒定律"}},
    {{"rule_type": "death_consequence", "description": "死亡代价与不可逆机制"}}
  ]
}}"""

    messages = [
        {"role": "system", "content": "你是网文世界观构建专家。必须输出纯合法JSON。"},
        {"role": "user", "content": prompt},
    ]

    res = await _bible_attempt(messages, session=session, user_id=user_id)
    data = _payload(res, "power_system")
    problems = _bible_problems(data, genre_primary) if data else []

    if problems:
        # 定向重试：把命中的问题点回灌，比整段重抽一次更可能改对。
        # 只重试一次 —— 两次都不干净就交给作者重试，不再拿模板顶上。
        messages = messages + [
            {"role": "assistant", "content": json.dumps(data, ensure_ascii=False)},
            {
                "role": "user",
                "content": "上一次输出有以下问题，请逐条修正后重新输出**完整**的 JSON：\n- "
                + "\n- ".join(problems),
            },
        ]
        retried_res = await _bible_attempt(messages, session=session, user_id=user_id)
        retried = _payload(retried_res, "power_system")
        if retried and not _bible_problems(retried, genre_primary):
            res, data = retried_res, retried

    if data and not _bible_problems(data, genre_primary):
        return _validated(
            LegacyOnboardingBibleResponse, data, label="世界观圣经"
        )

    if _is_simulated(res):
        # 只有 provider=fake（没有模型）才允许用模板；真实 provider 一律报错重试。
        return _fallback_bible(genre_primary, protagonist_name)

    raise _model_output_error(
        "世界观圣经",
        _bible_problems(data, genre_primary) if data else None,
    )


def _volume_goal_rows(
    payload: Any, plan_data: dict[str, Any]
) -> list[dict[str, Any]]:
    """建书时要写进 `projects.volume_ladder` 的全书阶梯。

    作者在规划阶段定过 `volume_plan` 就逐阶写；没定过就退回老行为（一阶）。
    两种输入都归一成同一个形状，后面的 INSERT 不必分支——分支写两遍 SQL 是
    这类「兼容旧草稿」需求最容易出错的地方。

    注意这里返回的是**阶梯**，不是卷行：建书只物化第一阶（见 `build_book`），
    之后每封一卷才从阶梯里抬下一阶。把 4 个卷壳全插进 `goals` 会让「上一卷写完
    了吗」永远看最后一卷（0 章），滚动开卷直接死锁。
    """
    raw = getattr(payload, "volume_plan", None) or {}
    volumes = raw.get("volumes") if isinstance(raw, dict) else None

    rows: list[dict[str, Any]] = []
    for idx, vol in enumerate(volumes or [], start=1):
        if not isinstance(vol, dict):
            continue
        title = str(vol.get("title") or "").strip() or f"第 {idx} 卷"
        goal = str(vol.get("goal") or "").strip()
        budget = vol.get("soft_chapter_budget")
        rows.append(
            {
                "volume_no": int(vol.get("volume_no") or idx),
                "title": title,
                "arena": str(vol.get("arena") or "").strip(),
                "goal": goal or plan_data.get("volume_goal", ""),
                "central_conflict": str(vol.get("central_conflict") or "").strip(),
                "exit_criteria": [
                    str(item).strip()
                    for item in (vol.get("exit_criteria") or [])
                    if str(item).strip()
                ],
                "exit_state": str(vol.get("exit_state") or "").strip(),
                "soft_chapter_budget": budget if isinstance(budget, dict) else {},
            }
        )

    if rows:
        return rows

    return [
        {
            "volume_no": 1,
            "title": plan_data.get("volume_title") or "第一卷：起势",
            "arena": "",
            "goal": plan_data.get("volume_goal") or "击败前期阻碍，完成立足",
            "central_conflict": "",
            "exit_criteria": [],
            "exit_state": "",
            "soft_chapter_budget": {},
        }
    ]


async def _project_intent(session: AsyncSession, project_id: str | None) -> dict[str, str]:
    """FR-DIR-13：排章阶段的作者意图（草稿项目通常还没填，空值即不注入）。"""
    if not project_id:
        return {"author_intent": "", "current_focus": ""}
    row = await fetch_one(
        session,
        "SELECT author_intent, current_focus FROM projects WHERE id = :pid",
        pid=project_id,
    )
    row = row or {}
    return {
        "author_intent": (row.get("author_intent") or "").strip(),
        "current_focus": (row.get("current_focus") or "").strip(),
    }


def _intent_block(intent: dict[str, str]) -> str:
    """意图块放在提示词最前面：排章先服从作者意图，再谈套路与硬约束。"""
    lines: list[str] = []
    if intent.get("author_intent"):
        lines.append(f"- 全书基调：{intent['author_intent']}")
    if intent.get("current_focus"):
        lines.append(f"- 当前聚焦：{intent['current_focus']}")
    if not lines:
        return ""
    return "\n作者意图（优先于任何通用套路与题材惯例，不得违背）：\n" + "\n".join(lines) + "\n"


def _opening_block(opening: dict[str, Any] | None) -> str:
    """把已选定的开局卡压成一段规划约束。

    这是「开局排在章节局面卡之前」的唯一理由：不把开局喂给排章，先定开局就只是
    多了一步点击——局面卡仍然会按模型自己的直觉写，与开局那一刻的处境打架。

    没有时间轴之后，这里只写**这一刻**：切入时刻与第一画面。
    不写「尚未发生清单」——未来还没确定，编不出来，也不该编。
    """
    if not isinstance(opening, dict):
        return ""

    from app.services.opening_conditions import render_opening_shot, resolve_opening_option

    shot = resolve_opening_option(opening)
    if not shot:
        # 没有开局镜头的条件对排章毫无用处：第一章从哪一刻开始写都没定。
        return ""

    block = render_opening_shot(shot)
    if not block:
        return ""
    return (
        "\n开局镜头（第 1 章必须从这一刻起势，不得跳过或提前）：\n"
        + block
        + "\n- 镜头以外的人、物、信息视为尚未发生，不得写成已经存在。\n"
    )


def _architecture_block(architecture: dict[str, Any] | None) -> str:
    """把已确认的叙事架构压成一段规划约束。

    这是「架构排在章节局面卡之前」的理由：单章是局部产物，没有宏观结构时，
    规划师会自己发明一条主线、埋一个不打算填的谜题、把双主线写成一条主线的
    附庸。三件事在单章阶段都看不出来，要到几十章后才炸。

    只取排章用得上的几项，并且**必须**带上「尚未决定的决定」：那是「这一章
    不许替作者拍板」的清单。不带这一句，规划师会顺手把结局方向定下来。
    """
    if not isinstance(architecture, dict):
        return ""

    def _item(value: Any) -> str:
        if isinstance(value, dict):
            return str(value.get("content") or "").strip()
        return str(value or "").strip()

    lines: list[str] = []
    spine = architecture.get("story_spine") or {}

    question = _item(spine.get("central_dramatic_question"))
    if question:
        lines.append("- 核心戏剧问题：" + question)

    chain: list[str] = []
    for step in spine.get("core_causal_chain") or []:
        if not isinstance(step, dict):
            continue
        content = str(step.get("content") or "").strip()
        if not content:
            continue
        role = str(step.get("causal_role") or "").strip()
        chain.append(f"{content}（{role}）" if role else content)
    if chain:
        lines.append(
            "- 类型杠杆（每一环是「规则 → 另一种读法 → 可达的反制层级」，"
            "至少踩到一环，读者才感觉得到这本书的类型味；具体怎么做由本单元决定）："
            + " → ".join(chain)
        )

    progression = _item(spine.get("progression_logic"))
    if progression:
        lines.append("- 推进逻辑：" + progression)

    threads = [item for item in architecture.get("narrative_threads") or [] if isinstance(item, dict)]
    main_lines = [
        f"{item.get('name') or item.get('local_key')}：目标={item.get('dramatic_goal') or '未定'}；"
        f"完成条件={item.get('completion_condition') or '未定'}"
        for item in threads
        if item.get("thread_type") == "main"
    ]
    if main_lines:
        lines.append("- 主线（多条主线是并列关系，不许把其中一条降级成另一条的附属剧情）：")
        lines.extend(f"  · {text}" for text in main_lines)
    side_lines = [
        str(item.get("name") or item.get("local_key"))
        for item in threads
        if item.get("thread_type") != "main"
    ]
    if side_lines:
        lines.append("- 支线：" + "、".join(side_lines))

    mystery_block = architecture.get("mystery_architecture") or {}
    mysteries = [
        item for item in mystery_block.get("mysteries") or [] if isinstance(item, dict)
    ]
    if mysteries:
        lines.append("- 谜题与开局可见异常（单章只能让读者看见异常，不许提前抖底）：")
        for item in mysteries:
            must = "必须最终回答" if item.get("final_answer_required") else "可以保留"
            anomaly = str(item.get("initial_anomaly") or "").strip()
            lines.append(
                f"  · {item.get('question') or item.get('local_key')}"
                f"（{must}；开局异常：{anomaly or '未定'}）"
            )

    characters = [
        item for item in architecture.get("character_architecture") or [] if isinstance(item, dict)
    ]
    if characters:
        lines.append(
            "- 人物叙事功能："
            + "；".join(
                f"{item.get('character_ref')}={item.get('narrative_role') or '未定'}"
                for item in characters
            )
        )

    ending = architecture.get("ending_requirements") or {}
    resolutions = [
        str(item.get("question") or "").strip()
        for item in ending.get("required_resolutions") or []
        if isinstance(item, dict) and str(item.get("question") or "").strip()
    ]
    if resolutions:
        lines.append("- 全书必须回答的问题（本章不用答，但不得往反方向写）：" + "；".join(resolutions))

    prohibited = [
        str(item.get("description") or "").strip()
        for item in ending.get("outcome_boundaries") or []
        if isinstance(item, dict) and item.get("boundary_type") == "prohibited"
    ]
    prohibited = [text for text in prohibited if text]
    if prohibited:
        lines.append("- 禁止的结局方向（硬约束）：" + "；".join(prohibited))

    # 默认倾向只是「往这边推」，不是「必须这样收」。把它标成硬约束会让
    # 规划师替读者把结局定死。
    defaults = [
        str(item.get("description") or "").strip()
        for item in ending.get("outcome_boundaries") or []
        if isinstance(item, dict) and item.get("boundary_type") == "default"
    ]
    defaults = [text for text in defaults if text]
    if defaults:
        lines.append(
            "- 默认倾向（读者可以在导演台走另一条路，不要把它当成必须兑现的硬约束）："
            + "；".join(defaults)
        )

    # 未决事项是「这一章不许替作者拍板」的清单。少了它，规划师会顺手把
    # 结局方向定下来——而「未决」本来就是作者故意留白的。
    open_items = [
        str(item.get("question") or "").strip()
        for item in architecture.get("unresolved_decisions") or []
        if isinstance(item, dict) and str(item.get("question") or "").strip()
    ]
    if open_items:
        lines.append(
            "- 尚未决定的决定（**不要替作者拍板**，本章局面卡里不许给出答案）："
            + "；".join(open_items)
        )

    if not lines:
        return ""
    return (
        "\n叙事架构（作者已确认；本章必须落在它规定的结构里，不得另起主线）：\n"
        + "\n".join(lines)
        + "\n"
    )


async def upsert_protagonist(
    session: AsyncSession,
    project_id: str,
    *,
    name: str,
    positioning: str = "",
) -> dict[str, Any]:
    """第 1 步：主角最小人物行先行落库（设计文档 §4.1）。

    文档把这一步排在内核之前，理由是内核的 `protagonist_id` 是必填的 UUID，
    必须有个真实行可以指。所以这里只写「姓名 + 一句话定位」，第 3 步建圣经时
    再把它补全成完整人物卡——**不是**先建完整人物再提炼内核。

    `(project_id, name)` 上有唯一约束，重复调用（重试、React StrictMode 双挂载）
    落在同一行上；已经补全过的字段不覆盖，免得把圣经写进去的人设擦回空白。
    """
    clean = (name or "").strip()
    if not clean:
        raise HardValidationFailed("protagonist name must not be empty")
    async with transaction(session):
        row = await fetch_one(
            session,
            """
            INSERT INTO characters (project_id, name, role, core_desire, status)
            VALUES (:pid, :name, 'protagonist', :positioning, 'alive')
            ON CONFLICT (project_id, name) DO UPDATE
               SET role = 'protagonist',
                   core_desire = COALESCE(NULLIF(characters.core_desire, ''),
                                          EXCLUDED.core_desire),
                   updated_at = now()
            RETURNING id, name, role, core_desire
            """,
            pid=project_id,
            name=clean,
            positioning=(positioning or "").strip(),
        )
        protagonist_id = str(row["id"]) if row else None
        if protagonist_id:
            await session.execute(
                text(
                    "UPDATE projects SET protagonist_id = :cid, updated_at = now() "
                    "WHERE id = :pid"
                ),
                {"cid": protagonist_id, "pid": project_id},
            )
    return {
        "id": protagonist_id,
        "name": row["name"] if row else clean,
        "role": "protagonist",
        "positioning": row["core_desire"] if row else (positioning or ""),
    }


async def complete_onboarding(
    session: AsyncSession,
    user_id: str,
    payload: OnboardingCompleteRequest,
) -> dict[str, Any]:
    """Atomically instantiate a fully configured project from onboarding data.

    When `payload.project_id` is set the wizard reuses the `planning` draft row
    created at step 1 (PRD v1.3 §15.3) instead of inserting a second project,
    so the shelf never shows an orphan 「立项中」 book next to the finished one.
    """
    async with transaction(session):
        selling_points = {
            "points": list(payload.selling_points or []),
            "one_liner": (payload.selling_points or [None])[0],
        }

        defaults = project_service.get_platform_creation_defaults(payload.platform_id)
        resolved_pov = payload.pov_mode or defaults["pov_mode"]
        resolved_scale = payload.story_scale or defaults["story_scale"]
        resolved_ch_target = payload.chapter_word_target if payload.chapter_word_target is not None else defaults["chapter_word_target"]
        resolved_wc_target = payload.word_count_target if payload.word_count_target is not None else defaults["word_count_target"]
        resolved_op_style = payload.opening_style or defaults["opening_style"]

        # 1. Projects
        if payload.project_id:
            draft = await fetch_one(
                session,
                """
                UPDATE projects
                SET title = :title, seed_idea = :seed, genre_primary = :genre,
                    genre_tags = :tags, platform_id = :platform,
                    tone = CAST(:tone AS JSONB),
                    selling_points = CAST(:selling AS JSONB),
                    pov_mode = :pov,
                    story_scale = :scale,
                    chapter_word_target = :ch_target,
                    word_count_target = :wc_target,
                    opening_style = :op_style,
                    -- 立项期的产物（金手指、对标建议、毒点预警）在正式表里没有
                    -- 归宿，清空就等于永久删除。转成只读的「立项档案」留着，
                    -- 作者建完书还能回头查当初为什么这么定。
                    setup_state = jsonb_build_object(
                        'schema', 2,
                        'intake', COALESCE(setup_state->'drafts', '{}'::jsonb),
                        'completed_at', to_jsonb(now())
                    ),
                    updated_at = now()
                WHERE id = :pid AND user_id = :uid AND status = 'planning'
                  AND archived_at IS NULL
                RETURNING *
                """,
                pid=str(payload.project_id),
                uid=user_id,
                title=payload.title,
                seed=payload.seed_idea,
                genre=payload.genre_primary or None,
                tags=["开局爽点", "金手指", "逆袭"],
                platform=payload.platform_id or None,
                tone=json_dumps(payload.tone),
                selling=json_dumps(selling_points),
                pov=resolved_pov,
                scale=resolved_scale,
                ch_target=resolved_ch_target,
                wc_target=resolved_wc_target,
                op_style=resolved_op_style,
            )
            if not draft:
                raise NotFound(
                    "onboarding draft not found or already completed",
                    details={"project_id": str(payload.project_id)},
                )
            p_row = draft
        else:
            p_row = await fetch_one(
                session,
                """
                INSERT INTO projects
                    (user_id, title, seed_idea, genre_primary, genre_tags, platform_id,
                     tone, status, state_version, current_branch, current_loop,
                     selling_points, pov_mode, story_scale, chapter_word_target, word_count_target, opening_style)
                VALUES
                    (:uid, :title, :seed, :genre, :tags, :platform,
                     CAST(:tone AS JSONB), 'planning', 0, 1, 1,
                     CAST(:selling AS JSONB),
                     :pov, :scale, :ch_target, :wc_target, :op_style)
                RETURNING *
                """,
                uid=user_id,
                title=payload.title,
                seed=payload.seed_idea,
                genre=payload.genre_primary or None,
                tags=["开局爽点", "金手指", "逆袭"],
                platform=payload.platform_id or None,
                tone=json_dumps(payload.tone),
                selling=json_dumps(selling_points),
                pov=resolved_pov,
                scale=resolved_scale,
                ch_target=resolved_ch_target,
                wc_target=resolved_wc_target,
                op_style=resolved_op_style,
            )
        project_id = str(p_row["id"])

        await session.execute(
            text(
                """
                INSERT INTO narrative_branches (project_id, branch_no, fork_state_version, reason)
                VALUES (:pid, 1, 0, 'onboarding initial branch')
                """
            ),
            {"pid": project_id},
        )

        # 2. 世界：Bible 内容写 v3 实体表，运行时状态写 world_runtime_state
        world_data = payload.world_bible or {}
        resolved_truth = world_data.get("hidden_truth")
        if not resolved_truth and isinstance(world_data.get("mystery_registry"), list):
            mysteries = [
                str(m.get("truth_answer") or m.get("question") or "").strip()
                for m in world_data.get("mystery_registry") or []
                if isinstance(m, dict)
            ]
            resolved_truth = "；".join([m for m in mysteries if m][:3])
        resolved_truth = resolved_truth or "世界的深层秘密"

        # 运行时状态（plugin_state / loop_policy / hidden_truth）进 world_runtime_state：
        # 它们不是 Bible 内容，却被十几个运行时模块直接读写。
        await session.execute(
            text(
                """
                INSERT INTO world_runtime_state
                    (project_id, plugin_state, loop_policy, hidden_truth)
                VALUES
                    (:pid, '{}'::jsonb, '{"enabled": false}'::jsonb, :truth)
                ON CONFLICT (project_id) DO UPDATE
                   SET hidden_truth = EXCLUDED.hidden_truth,
                       updated_at = now()
                """
            ),
            {"pid": project_id, "truth": resolved_truth},
        )

        # Bible 内容：整份写入 v3 实体表并直接确认（建书 = 作者已确认这一版）。
        # `ambient_transaction` 让 store 内部的 `transaction()` 不提前 COMMIT，
        # 否则建书会在 Bible 与章节之间留下半截状态。
        if world_data:
            async with ambient_transaction(session):
                written = await bible_store.write_legacy_document(
                    session,
                    project_id,
                    world_data,
                    source="onboarding",
                    change_reason="Onboarding Wizard setup",
                    user_id=user_id,
                )
                await bible_store.confirm_bible(session, project_id, user_id=user_id)
                _ = written

        # 3. Characters
        char_id_map: dict[str, str] = {}
        protagonist_id: str | None = None
        for c in payload.characters:
            c_name = c.get("name", "未命名")
            # 写库边界上的最后一道收敛：`characters.role` 是枚举，
            # `role_tier` 的 primary_support / recurring_guest、旧 Bible 的
            # mentor / foil 都不是枚举值，直接写会 500。详见 character_roles。
            c_cid = str(c.get("character_id") or c.get("id") or "").strip()
            c_role = normalize_character_role(
                c.get("role") or c.get("role_tier"), character_id=c_cid
            )
            c_traits = c.get("traits") or c.get("stable_traits") or c.get("persona_tags") or []
            res = await session.execute(
                text(
                    """
                    INSERT INTO characters
                        (project_id, name, role, core_desire, core_fear, flaw, traits,
                         speech_style, status, current_goal, emotion, power_state)
                    VALUES
                        (:pid, :name, :role, :desire, :fear, :flaw, :traits,
                         :speech, 'alive', :goal, 'calm', CAST(:power AS JSONB))
                    -- 第 1 步已经落过主角的最小行（文档 §4.1）：这里把它补全，
                    -- 而不是再插一行同名的。否则 UNIQUE (project_id, name) 直接
                    -- 撞车，或者（更糟）出现两个主角。
                    ON CONFLICT (project_id, name) DO UPDATE
                       SET role = EXCLUDED.role,
                           core_desire = EXCLUDED.core_desire,
                           core_fear = EXCLUDED.core_fear,
                           flaw = EXCLUDED.flaw,
                           traits = EXCLUDED.traits,
                           speech_style = EXCLUDED.speech_style,
                           power_state = EXCLUDED.power_state,
                           updated_at = now()
                    RETURNING id
                    """
                ),
                {
                    "pid": project_id,
                    "name": c_name,
                    "role": c_role,
                    "desire": c.get("core_desire") or c.get("baseline_goal") or "",
                    "fear": c.get("core_fear", ""),
                    "flaw": c.get("flaw") or c.get("personality") or "",
                    "traits": c_traits,
                    "speech": c.get("speech_style", ""),
                    "goal": f"推进{c_name}的目标",
                    "power": json_dumps({"level": c.get("initial_level", 1)}),
                },
            )
            cid = str(res.mappings().one()["id"])
            char_id_map[c_name] = cid
            if c_role == "protagonist" and not protagonist_id:
                protagonist_id = cid

        # 3b. Relationships. Without at least one bond the Director can only
        # offer main-line options; character_growth / reversal need a relation.
        if protagonist_id:
            for c in payload.characters:
                other_id = char_id_map.get(c.get("name", "未命名"))
                if not other_id or other_id == protagonist_id:
                    continue
                relation_type = "rival" if c.get("role") == "antagonist" else "ally"
                await session.execute(
                    text(
                        """
                        INSERT INTO character_relationships
                            (project_id, from_character, to_character, relation_type,
                             affinity, trust, stance, secrets)
                        VALUES
                            (:pid, :frm, :to, :rel, 0, 0, 'neutral', '{}'::jsonb)
                        ON CONFLICT (project_id, from_character, to_character) DO NOTHING
                        """
                    ),
                    {
                        "pid": project_id,
                        "frm": protagonist_id,
                        "to": other_id,
                        "rel": relation_type,
                    },
                )

        # 4. Plan version
        #
        # 局面卡补建成「按章号索引的 chapters」：页面拿到的是 `chapter_no: 1`，
        # 而导演台按**全书章号**读快照（`_load_chapter_and_blueprint`）。不补这一步，
        # 建出来的书一打开导演台就退化成兜底蓝图，作者明明确认过局面卡却看不到它。
        # 补建只改 `chapter_no`，不碰任何作者看得见的内容。
        raw_plan = payload.plan
        plan_data = dict(raw_plan)
        plan_data["chapters"] = [
            {**ch, "chapter_no": int(ch.get("chapter_no") or idx)}
            for idx, ch in enumerate(raw_plan.get("chapters") or [], start=1)
            if isinstance(ch, dict)
        ]
        plan_data["total_chapters_planned"] = len(plan_data["chapters"])
        # 卷结构与章节骨架一起进快照：它们是同一份「规划」的两个粒度，
        # 分开存只会让「这本书打算怎么写」有两个真相源。
        snapshot_data = dict(plan_data)
        if getattr(payload, "volume_plan", None):
            snapshot_data["volume_plan"] = payload.volume_plan
        plan_ver = await session.execute(
            text(
                """
                INSERT INTO plan_versions
                    (project_id, version, kind, plan_snapshot, note, is_current)
                VALUES
                    (:pid, 1, 'master', CAST(:snapshot AS JSONB), 'Onboarding cascade plan', TRUE)
                RETURNING id
                """
            ),
            {"pid": project_id, "snapshot": json_dumps(snapshot_data)},
        )
        plan_ver_id = str(plan_ver.mappings().one()["id"])

        await session.execute(
            text("UPDATE projects SET current_plan_version_id = :pvid WHERE id = :pid"),
            {"pvid": plan_ver_id, "pid": project_id},
        )

        # 5. Goals: book -> volume(s) -> per-chapter.
        # The demo fixture has all three levels; onboarding used to create only a
        # volume goal, which left `chapters.goal_id` NULL and made structural
        # completion (and therefore `goal_reached`) unreachable forever.
        #
        # 作者在规划阶段定过 `volume_plan` 就逐阶写进阶梯，没定过就退回
        # 「一阶 + plan.volume_goal」的老行为（旧草稿还能建书）。**只物化第一阶**，
        # 其余留在 `projects.volume_ladder` 里等封卷时抬。
        # 开篇这几章的 goal 一律挂第一阶——它们属于开篇卷，这是规划阶段的约定。
        volume_rows = _volume_goal_rows(payload, plan_data)
        book_goal = await session.execute(
            text(
                """
                INSERT INTO goals
                    (project_id, parent_id, level, ref_no, title, description,
                     status, progress, structural_completion, promised_payoff,
                     hook_type, plan_version_id)
                VALUES
                    (:pid, NULL, 'book', 1, :title, :description, 'active',
                     0.02, 0.02, :payoff, 'milestone', :plan)
                RETURNING id
                """
            ),
            {
                "pid": project_id,
                "title": f"{payload.title}（全书）",
                # 全书目标优先用「最后一卷收束后世界变成什么样」，那才是全书的终点。
                "description": volume_rows[-1]["exit_state"] or plan_data.get("volume_goal", ""),
                "payoff": volume_rows[-1]["exit_state"] or plan_data.get("volume_goal", ""),
                "plan": plan_ver_id,
            },
        )
        book_goal_id = str(book_goal.mappings().one()["id"])

        # 卷：**只物化第一阶**，其余进阶梯（`projects.volume_ladder`）。
        #
        # 旧实现把 4 个卷壳一次全插进 goals，于是每章都挂第一卷、后三卷永远 0 章，
        # 而 `plan_next_volume` 取最后一卷判「上一卷写完没有」——永远 409。
        # 现在卷是「写到哪抬到哪」：封一卷，才从阶梯里抬下一阶（volume_state）。
        first = volume_rows[0]
        vol_goal = await session.execute(
            text(
                """
                INSERT INTO goals
                    (project_id, parent_id, level, ref_no, title, description,
                     status, progress, structural_completion, promised_payoff,
                     hook_type, plan_version_id, start_chapter, completion_detail)
                VALUES
                    (:pid, :parent, 'volume', :ref, :title, :description, 'active',
                     0.05, 0.05, :payoff, 'milestone', :plan, 1, CAST(:detail AS JSONB))
                RETURNING id
                """
            ),
            {
                "pid": project_id,
                "parent": book_goal_id,
                "ref": first["volume_no"],
                "title": first["title"],
                "description": first["goal"],
                "payoff": first["exit_state"] or first["goal"],
                "plan": plan_ver_id,
                "detail": json_dumps(
                    {
                        "arena": first.get("arena") or "",
                        "central_conflict": first.get("central_conflict") or "",
                        "exit_criteria": list(first.get("exit_criteria") or []),
                        "soft_chapter_budget": first.get("soft_chapter_budget") or {},
                        "source": "ladder",
                    }
                ),
            },
        )
        vol_goal_id = str(vol_goal.mappings().one()["id"])

        await session.execute(
            text(
                "UPDATE projects SET volume_ladder = CAST(:ladder AS JSONB), "
                "updated_at = now() WHERE id = :pid"
            ),
            {"pid": project_id, "ladder": json_dumps(volume_rows)},
        )

        # 6. Plot thread & Foreshadow
        thread_res = await session.execute(
            text(
                """
                INSERT INTO plot_threads
                    (project_id, name, type, state, promised_payoff_chapter)
                VALUES
                    (:pid, :name, 'main', 'open', :payoff_chapter)
                RETURNING id
                """
            ),
            {
                "pid": project_id,
                # `plot_threads.name` 是 VARCHAR(100)，而 `volume_goal` 是模型
                # 自由发挥的整句（样例里就有 40 字，真实输出更长）。`主线：`
                # 再占 3 个字，超长时 INSERT 会抛
                # `value too long for type character varying(100)`，建书在
                # 最后一步 500——前面生成的圣经/大纲全白做。宁可截断。
                "name": clip_text(
                    f"主线：{plan_data.get('volume_goal') or payload.title}", 100
                ),
                "payoff_chapter": max(
                    1, len(plan_data.get("chapters", []) or [1])
                ),
            },
        )
        thread_id = str(thread_res.mappings().one()["id"])

        await session.execute(
            text(
                """
                INSERT INTO foreshadows
                    (project_id, related_thread_id, content, state, importance,
                     planted_chapter, reveal_plan_chapter)
                VALUES
                    (:pid, :tid, :content, 'planted', 3, 1, :reveal)
                """
            ),
            {
                "pid": project_id,
                "tid": thread_id,
                "content": (
                    payload.world_bible.get("hidden_truth")
                    or plan_data.get("volume_goal")
                    or "核心秘密的第一次露头"
                )[:80],
                "reveal": max(2, len(plan_data.get("chapters", []) or [1])),
            },
        )


        # 7. Chapters, Scenes, Beats
        first_chapter_id: str | None = None
        chapters = plan_data.get("chapters", [])
        # FR-ONB-08：向导选定的篇幅档位落到每一章上，校审的字数硬校验据此取区间。
        chapter_preset = length.normalize_preset(
            payload.length_preset or length.DEFAULT_PRESET
        )
        for ch_index, ch in enumerate(chapters, start=1):
            # 章号/场号/拍号一律由位置决定，不信任模型给的 seq：
            # `chapters(project_id, chapter_no)`、`scenes(chapter_id, seq)`、
            # `beats(scene_id, seq)` 都是唯一约束，模型漏写或复用同一个 seq
            # 时整次开书会以 IntegrityError 500 结束（作者只看到「服务内部错误」）。
            ch_no = ch_index
            ch_title = ch.get("title") or f"第{ch_no}章"
            ch_status = "directing" if ch_no == 1 else "outlined"
            scenes = ch.get("scenes") or []

            # Chapter-level goal: without it `_recompute_goals` returns early and
            # the chapter can never reach `goal_reached`.
            must_happen = [
                text_value
                for text_value in [
                    ch.get("goal_text"),
                    *[sc.get("goal_text") for sc in scenes],
                ]
                if text_value
            ]
            goal_res = await session.execute(
                text(
                    """
                    INSERT INTO goals
                        (project_id, parent_id, level, ref_no, title, description,
                         must_happen, promised_payoff, hook_type, structural_completion,
                         status, plan_version_id)
                    VALUES
                        (:pid, :parent, 'chapter', :no, :title, :description,
                         CAST(:must AS JSONB), :payoff, :hook, 0, 'active', :plan)
                    RETURNING id
                    """
                ),
                {
                    "pid": project_id,
                    "parent": vol_goal_id,
                    "no": ch_no,
                    "title": ch_title,
                    "description": ch.get("conflict", ""),
                    "must": json_dumps(must_happen),
                    "payoff": ch.get("hook_text", ""),
                    # 旧实现全书硬编码 'mystery'：每章同一种收尾方式，读者很
                    # 快就摸清套路。这里按章节自带信息推断，推断不出再按章号
                    # 在钩子类型之间轮换。
                    "hook": craft.infer_hook_type({**ch, "chapter_no": ch_no}),
                    "plan": plan_ver_id,
                },
            )
            ch_goal_id = str(goal_res.mappings().one()["id"])

            c_res = await session.execute(
                text(
                    """
                    INSERT INTO chapters
                        (project_id, chapter_no, title, goal_id, status, pov_character,
                         word_count, state_version_before, state_version_after, recap,
                         plan_version_id, length_preset)
                    VALUES
                        (:pid, :no, :title, :goal, :status, :pov, 0, 0, 0, :recap, :plan,
                         :preset)
                    RETURNING id
                    """
                ),
                {
                    "pid": project_id,
                    "no": ch_no,
                    "title": ch_title,
                    "goal": ch_goal_id,
                    "status": ch_status,
                    "pov": protagonist_id,
                    "recap": ch.get("goal_text", ""),
                    "plan": plan_ver_id,
                    "preset": chapter_preset,
                },
            )
            ch_id = str(c_res.mappings().one()["id"])

            if ch_no == 1:
                first_chapter_id = ch_id

            for sc_index, sc in enumerate(scenes, start=1):
                sc_seq = sc_index
                sc_res = await session.execute(
                    text(
                        """
                        INSERT INTO scenes
                            (project_id, chapter_id, seq, pov_character, location_name,
                             goal_text, conflict, outcome, summary)
                        VALUES
                            (:pid, :cid, :seq, :pov, :loc, :goal, :conflict, NULL, :sum)
                        RETURNING id

                        """
                    ),
                    {
                        "pid": project_id,
                        "cid": ch_id,
                        "seq": sc_seq,
                        "pov": protagonist_id,
                        "loc": sc.get("location_name") or "未知地点",
                        "goal": sc.get("goal_text", ""),
                        "conflict": sc.get("conflict", ""),
                        "sum": sc.get("summary", ""),
                    },
                )
                sc_id = str(sc_res.mappings().one()["id"])

                beats = sc.get("beats") or []
                for bt_index, bt in enumerate(beats, start=1):
                    await session.execute(
                        text(
                            """
                            INSERT INTO beats
                                (project_id, chapter_id, scene_id, seq, beat_type, delta_summary)
                            VALUES
                                (:pid, :cid, :sid, :seq, :type, :delta)
                            """
                        ),
                        {
                            "pid": project_id,
                            "cid": ch_id,
                            "sid": sc_id,
                            "seq": bt_index,
                            "type": craft.normalize_beat_type(bt.get("beat_type")),
                            "delta": bt.get("summary", ""),
                        },
                    )

        # 8. The project is playable now: move it out of `planning` the same way
        # the demo fixture does, otherwise the workspace still looks unplanned.
        await session.execute(
            text(
                "UPDATE projects SET status = 'serializing', updated_at = now() "
                "WHERE id = :pid"
            ),
            {"pid": project_id},
        )

        # 8b. 初始认知（T=0）：谁此刻知道什么。
        # 这一块以前完全为空，直接导致「第一章就写朋友早就知道」这类前提错误。
        # 只写「开篇前就为真」的事实，隐藏真相不在这里——它要等揭示事件。
        await _seed_initial_knowledge(session, project_id, payload, protagonist_id)

        # 8c. 契约：平台不变量 + 结构要求 + （若有）由故事内核派生的条款。
        # 有内核时不再另插一份 default_clauses —— 派生结果已经**包含**平台
        # 不变量，两者叠加会让闸门对同一条规则求值两次、同一条违规报两遍。
        #
        # 开书向导第 4 步编译过结构性契约时，闸门条款以**那份编译结果**为准：
        # 它带着判定器与规划节点范围，直接由契约文档投影而来。用内核重新派生
        # 一套，就会出现「作者确认的文档说 4 条，闸门查的却是另外几条」——
        # 两份契约同名不同内容，是最难查的一类不一致。
        kernel_payload = getattr(payload, "kernel", None)
        compiled_clauses = getattr(payload, "contract_clauses", None)
        if kernel_payload:
            await kernel_service.materialize_kernel(
                session,
                project_id,
                kernel_payload,
                user_id=user_id,
                source=kernel_service.SOURCE_AUTHOR,
                # 主角引用是 projects 的列（§6.1），不是 Kernel 文档字段：
                # 建书时把解析阶段拿到的 protagonist_id 回填进去。
                protagonist_id=protagonist_id,
            )
        if compiled_clauses:
            clauses = compiled_clauses
        elif kernel_payload:
            clauses = kernel_service.derive_clauses(kernel_payload)
        else:
            clauses = contract_service.default_clauses()
        await contract_service.insert_contract(
            session,
            project_id,
            clauses,
            # 有内核/编译契约时这份契约混了模型派生条款，来源不能再写 system ——
            # `source` 是「这套条款谁定的」的答案，写错会让审计链失真。
            source=(
                contract_service.SOURCE_MODEL
                if (kernel_payload or compiled_clauses)
                else contract_service.SOURCE_SYSTEM
            ),
            status=contract_service.STATUS_CONFIRMED,
            user_id=user_id,
        )

        # 8d. Baseline Contract v0：作者在第 4 步确认的那份**约束文档**。
        # 与上面的条款不是同一件东西：条款每条绑判定器（闸门查），文档每条带
        # source_refs（可追溯、给作者看）。两者共用一个版本号，一起落、一起升。
        contract_payload = getattr(payload, "contract", None)
        if contract_payload:
            if isinstance(contract_payload, dict) and (
                contract_payload.get("contract_version") == "2.0"
                or "timeline_guards" in contract_payload
            ):
                # v2 形状无法用 `ContractDocument` 校验，原样存进契约文档表。
                await contract_document_service.write_raw_contract_document(
                    session, project_id, contract_payload
                )
            else:
                try:
                    document, _ = contract_document_service.validate_document(contract_payload)
                    # 空契约不能当成「已确认」：它既拦不住任何东西，也没给后续章节方向。
                    contract_document_service.enforce_compiled(document)
                    # 写进库就是**这一版被确认了**（`contract_version` 同时在 8c 升版）。
                    # 规则若还标 proposed，契约页会一边显示「已确认 v1」，一边把每条都
                    # 标成「待确认」——同一份文档自相矛盾。
                    document = document.model_copy(
                        update={
                            "lifecycle_status": "confirmed",
                            "narrative_constraints": {
                                key: [
                                    rule.model_copy(update={"status": "confirmed"})
                                    for rule in entries
                                ]
                                for key, entries in document.narrative_constraints.items()
                            },
                        }
                    )
                    await contract_document_service.write_contract_document(
                        session, project_id, document
                    )
                except HardValidationFailed:
                    raise
                except Exception as exc:
                    logger.warning("Falling back to raw json for contract payload: %s", exc)
                    await contract_document_service.write_raw_contract_document(
                        session, project_id, contract_payload
                    )

        # 8e. OpeningConditions（开局条件，Stage 5）：故事正式开始那一刻的初始条件。
        # 它不是 Genesis，而是 Genesis 的**输入**：Genesis 冻结的是状态，这一份
        # 定的是「从哪一刻开始算」。锚点没确认就不许落库——Genesis 不可重写，
        # 不能在不知道时间起点的情况下把它冻结掉。
        opening_payload = getattr(payload, "opening_conditions", None)
        opening_label: str | None = None
        opening_version: str | None = None
        if opening_payload:
            opening_selection, _ = opening_conditions_service.validate_selection(
                opening_payload
            )
            opening_selection.confirmed = True
            chosen_card = opening_conditions_service.resolve_opening_option(
                opening_selection.model_dump(mode="json")
            )
            opening_label = str(chosen_card.get("label") or "") or None
            opening_version = opening_selection.opening_conditions_version
            await opening_conditions_service.write_selection(
                session, project_id, opening_selection
            )

        # 8f. Genesis（初始世界状态，Stage 6）：故事开始那一刻的客观状态。
        # 它和 Opening Conditions 不是一件事：那一份是**约束**（从哪一刻开始），
        # 这一份是**状态**（那一刻是什么样）。确认之前不许落库——Genesis 写进
        # 快照就冻结，之后所有 Delta 都以它为基准。
        #
        # 没有 genesis 字段时保持旧行为（这一列留 NULL）：早期项目没有这一阶段，
        # 建书时没有可确认的文档。但**给了草案没确认**必须拦下——那才是真正的
        # 「拿一份没人看过的初始状态开书」。
        genesis_payload = getattr(payload, "genesis", None)
        genesis_document: dict[str, Any] | None = None
        if genesis_payload:
            genesis_model = genesis_service.enforce_confirmed(
                genesis_payload
            )
            genesis_document = (
                genesis_model.model_dump(mode="json")
                if hasattr(genesis_model, "model_dump")
                else (dict(genesis_model) if isinstance(genesis_model, dict) else {})
            )
            # 交叉自检的结论只记日志：作者在确认那一步已经看见过，建书不该
            # 因为「还有域没初始化」而失败——那是正常状态，不是错误。
            for problem in genesis_service.genesis_problems(
                genesis_model, opening_payload
            ):
                logger.info(
                    "genesis 自检（%s）：%s — %s",
                    problem.get("field"),
                    problem.get("issue"),
                    project_id,
                )
            # 用**写进去的那一份**：`write_genesis` 会在客户端没走确认接口时
            # 补盖 `confirmed_at`，拿本地 model_dump 去写 source_refs 会漏掉它。
            genesis_document = await genesis_service.write_genesis(
                session, project_id, genesis_model
            )

        # 8g. Narrative Architecture（叙事架构，Stage 7）：故事由哪些线构成、
        # 怎么走完。它是**设计**而不是状态：不进快照，只存项目列，并把版本与
        # 确认时间记进快照的 source_refs——事后要回答「第一章为什么这么写」，
        # 顺着那一行能找回当时用的那份架构。
        #
        # 没有 architecture 字段时保持旧行为（这一列留 NULL）：早期项目没有这
        # 一阶段。但**给了草案没确认**必须拦下：细纲是照着它生成的。
        architecture_payload = getattr(payload, "architecture", None)
        architecture_document: dict[str, Any] | None = None
        if architecture_payload:
            architecture_model = architecture_service.enforce_confirmed(
                architecture_payload
            )
            architecture_document = (
                architecture_model.model_dump(mode="json")
                if hasattr(architecture_model, "model_dump")
                else (dict(architecture_model) if isinstance(architecture_model, dict) else {})
            )
            # 交叉自检的结论只记日志：作者在确认那一步已经看见过，建书不该
            # 因为「还有决定没定」而失败——那是正常状态，不是错误。
            for problem in architecture_service.architecture_problems(
                architecture_model,
                bible=payload.world_bible,
                opening=opening_payload,
                contract=contract_payload,
            ):
                logger.info(
                    "architecture 自检（%s）：%s — %s",
                    problem.get("field"),
                    problem.get("issue"),
                    project_id,
                )
            # 同上：用写进去的那一份，确认时间才不会被漏掉。
            architecture_document = await architecture_service.write_architecture(
                session, project_id, architecture_model
            )

        # 9. Genesis：初始 World State + 初始 Narrative State，写入后冻结。
        # 之后所有状态都是 project(Genesis + Canon)。早先这里还额外写一份
        # kind='baseline' 的快照，那是同一份状态的两个副本。
        await runtime_service.insert_baseline(
            session,
            project_id,
            user_id=user_id,
            status="confirmed",
            source_refs={
                "world_bible_version": 1,
                "contract_version": 1,
                "plan_version_id": plan_ver_id,
                "origin": "onboarding",
                # Genesis 是 L0 资产：不只记「由哪一版圣经/契约/规划生成」，
                # 还要记「按哪一刻冻结的」。事后要回答「为什么第一章的世界
                # 是这个样子」，这一行是唯一线索。
                "opening_label": opening_label,
                "opening_conditions_version": opening_version,
                "genesis_version": (
                    genesis_document.get("genesis_version") if genesis_document else None
                ),
                "genesis_confirmed_at": (
                    (genesis_document.get("metadata") or {}).get("confirmed_at")
                    if genesis_document
                    else None
                ),
                # 架构不是状态，所以只记版本与确认时间：细纲与 Core Bible 都是
                # 照它写的，没有这一行就无法回答「当初按哪份设计写的」。
                "architecture_version": (
                    architecture_document.get("schema_version")
                    if architecture_document
                    else None
                ),
                "architecture_confirmed_at": (
                    (architecture_document.get("metadata") or {}).get("confirmed_at")
                    if architecture_document
                    else None
                ),
            },
            # Genesis 文档随快照一起冻结：`state` 是 reducer 从事实表推出的
            # 投影（新书几乎是空的），作者确认过的初始状态在这一份里。
            genesis=genesis_document,
        )

    return {
        "project_id": project_id,
        "title": payload.title,
        "first_chapter_id": first_chapter_id,
        "status": "ready",
    }


async def _seed_initial_knowledge(
    session: AsyncSession,
    project_id: str,
    payload: OnboardingCompleteRequest,
    protagonist_id: str | None,
) -> None:
    """写入故事原点（T=0）的「谁知道什么」。

    只放开篇前就成立的事实：身份、已知关系、作者显式给出的金手指认知。
    隐藏真相（hidden_truth）不在其中——它必须通过正文里的揭示事件进入认知，
    否则读者还没看到，角色就先知道了。
     """
    characters = {
        str(c.get("name") or ""): c
        for c in payload.characters
        if isinstance(c, dict) and c.get("name")
    }
    if not characters:
        return

    ids = await fetch_all(
        session,
        "SELECT id, name, role FROM characters WHERE project_id = :pid",
        pid=project_id,
    )
    id_by_name = {str(row["name"]): str(row["id"]) for row in ids}
    name_by_id = {str(row["id"]): str(row["name"]) for row in ids}

    rows: list[dict[str, Any]] = []
    for name, char_id in id_by_name.items():
        role = characters.get(name, {}).get("role") or "supporting"
        rows.append(
            {
                "character_id": char_id,
                "fact_key": "identity.self",
                "fact": f"我是{name}，在这部故事里担任{role}。",
                "retention": "persistent_across_loops" if char_id == protagonist_id else "per_loop",
            }
        )

    relationships = await fetch_all(
        session,
        "SELECT from_character, to_character, relation_type FROM character_relationships "
        "WHERE project_id = :pid",
        pid=project_id,
    )
    for rel in relationships:
        frm = name_by_id.get(str(rel["from_character"]))
        to = name_by_id.get(str(rel["to_character"]))
        if not frm or not to:
            continue
        rel_type = str(rel["relation_type"])
        rows.append(
            {
                "character_id": str(rel["from_character"]),
                "fact_key": f"relationship.{to}",
                "fact": f"我知道{to}是我的{rel_type}。",
                "retention": "persistent_across_loops"
                if str(rel["from_character"]) == protagonist_id
                else "per_loop",
            }
        )
        rows.append(
            {
                "character_id": str(rel["to_character"]),
                "fact_key": f"relationship.{frm}",
                "fact": f"我知道{frm}是我的{rel_type}。",
                "retention": "persistent_across_loops"
                if str(rel["to_character"]) == protagonist_id
                else "per_loop",
            }
        )

    # 金手指：只有作者显式给过，主角才在开篇时知道它存在；知道存在 ≠ 知道代价。
    golden = (payload.golden_finger or {}) if isinstance(payload.golden_finger, dict) else {}
    golden_name = str(golden.get("name") or "").strip()
    if protagonist_id and golden_name:
        rows.append(
            {
                "character_id": protagonist_id,
                "fact_key": "golden_finger.exists",
                "fact": f"我拥有{golden_name}，但还不清楚它的全部代价。",
                "retention": "persistent_across_loops",
            }
        )

    for row in rows:
        await session.execute(
            text(
                """
                INSERT INTO character_knowledge
                    (project_id, character_id, fact, fact_key, known_at_chapter,
                     known_at_loop, retention, source)
                VALUES
                    (:pid, :cid, :fact, :key, 1, 1, :retention, 'onboarding')
                ON CONFLICT (project_id, character_id, fact_key, known_at_loop)
                DO NOTHING
                """
            ),
            {
                "pid": project_id,
                "cid": row["character_id"],
                "fact": row["fact"],
                "key": row["fact_key"],
                "retention": row["retention"],
            },
        )
