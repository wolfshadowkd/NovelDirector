from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import (
    OnboardingAnalyzeResponse,
    OnboardingBibleResponse,
    OnboardingCompleteRequest,
    OnboardingMarketFitResponse,
    OnboardingPlanResponse,
)
from app.services import craft, length
from app.services.common import checksum, clip_text, json_dumps, transaction
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.state.state_view import load_state

logger = logging.getLogger("noveldirector.onboarding")


def _is_simulated(res: GatewayResponse) -> bool:
    """`provider=fake` 不是「模型答坏了」，而是根本没有模型——离线演示与测试专用。

    只有这一种情况允许拿手写模板顶上。真实 provider 答坏了必须让作者重试：
    否则作者会以为自己看到的是模型方案，而那些句子是我们写的。
    """
    return res.provider == "fake"


def _payload(res: GatewayResponse, key: str) -> dict[str, Any] | None:
    """取出可用的 JSON 载荷：必须是 dict 且带 `key`，否则当作没给。"""
    data = res.parsed_json
    if isinstance(data, dict) and key in data:
        return data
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


def _validated[ModelT: BaseModel](
    model: type[ModelT], data: Any, *, label: str
) -> ModelT:
    """把模型返回的 dict 收进契约模型；形状不对时给 422，而不是 500。

    裸 `Model(**data)` 在模型少给一个字段时抛的是 pydantic ValidationError，
    落到全局 handler 就是 500「服务内部错误」——作者等了十几秒，只拿到一句看不懂
    的话，也分不清该重试还是该改输入。线上真实发生过（`tone` 被写进
    `protagonist` 里，见 `_repair_analyze_shape`）。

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

BENCHMARK_SEEDS = [
    {
        "title": "诡秘之主",
        "platform_id": "qidian",
        "genre_primary": "suspense",
        "genre_tags": ["西方奇幻", "蒸汽朋克", "克苏鲁", "升级流"],
        "synopsis": "周明瑞穿越到异界维多利亚风的鲁恩王国，成为克莱恩·莫雷蒂，通过灰雾之上的神秘空间建立塔罗会，沿占卜家序列步步晋升神明。",
        "why_benchmark": "起点现象级作品。严密的22条序列魔药晋升体系、塔罗会马甲博弈、严谨伏笔回收与宏大世界观铺展标杆。",
    },
    {
        "title": "宿命之环",
        "platform_id": "qidian",
        "genre_primary": "suspense",
        "genre_tags": ["西方奇幻", "调查员", "双序列", "神秘学"],
        "synopsis": "卢米安在科尔杜村陷入时间循环与噩梦仪式，为解开循环踏入猎人与宿命双途径，探索灾祸背后的深渊真相。",
        "why_benchmark": "诡秘第二部，起点双途径与循环开局范本。强悬疑开局、高压局势下的心理博弈与多方势力潜伏。",
    },
    {
        "title": "凡人修仙传",
        "platform_id": "qidian",
        "genre_primary": "xianxia",
        "genre_tags": ["凡人流", "苟道", "修真", "升级流"],
        "synopsis": "山村穷小子韩立偶然得到神秘小绿瓶，以平庸灵根谨小慎微步步为营，杀伐果断飞升仙界。",
        "why_benchmark": "起点凡人流鼻祖。谨小慎微的主角性格、催熟灵草的纯辅助金手指机制、战力平衡与长线养成经典。",
    },
    {
        "title": "道诡异仙",
        "platform_id": "qidian",
        "genre_primary": "suspense",
        "genre_tags": ["克苏鲁", "中式民俗", "精神撕裂", "惊悚"],
        "synopsis": "李火旺分不清现代精神病院与恐怖修真异界的真假虚妄，作为心素在充满血肉污秽的诡异世界中挣扎求存。",
        "why_benchmark": "起点中式克苏鲁天花板。极致的认知混乱与双重视角冲突，强情绪共鸣与压迫感叙事。",
    },
    {
        "title": "大奉打更人",
        "platform_id": "qidian",
        "genre_primary": "xianxia",
        "genre_tags": ["探案", "朝堂", "幽默", "装逼爽文"],
        "synopsis": "警校毕业的许七安穿越大奉王朝，从打更人小卒做起，凭借刑侦技能与诗词装逼破获奇案，卷入皇权与武夫气运争夺。",
        "why_benchmark": "起点爽点节奏与轻喜剧典范。案情推理驱动主线，诗词装逼与装腔作势的情绪兑现极快，读者互动度极高。",
    },
    {
        "title": "深海余烬",
        "platform_id": "qidian",
        "genre_primary": "scifi",
        "genre_tags": ["克苏鲁", "幽灵船", "世界观探索", "日常反差"],
        "synopsis": "邓肯意外成为失乡号幽灵船船长，在充满诡异深海与异象的无垠海世界探索文明真相，收养人偶与邪教徒。",
        "why_benchmark": "宏大探索流标杆。强世界观架构、无敌背景但通过小人物视角的反差温情与幽默铺开。",
    },
    {
        "title": "斩神：我在精神病院学斩神",
        "platform_id": "fanqie",
        "genre_primary": "apocalypse",
        "genre_tags": ["都市异能", "神明复苏", "热血守夜", "群像"],
        "synopsis": "林七夜双眼失明却在黑夜中窥见神明，成为大夏守夜人第五支预备队，以凡人之躯比肩神明。",
        "why_benchmark": "番茄现象级天花板。极致快节奏、高燃台词、守夜人宣誓等高情绪价值爆点，黄金前三章危机与金手指觉醒极速展开。",
    },
    {
        "title": "十日终焉",
        "platform_id": "fanqie",
        "genre_primary": "time_loop",
        "genre_tags": ["无限流", "智斗", "生死游戏", "高智商"],
        "synopsis": "齐夏与各色幸存者坠入终焉之地，必须在十日内通过致命规则游戏收集生道，破解记忆被抹去的无限轮回。",
        "why_benchmark": "番茄烧脑智斗标杆。严密的规则解谜设计、多人物博弈反转、伏笔层层剥茧与绝望中的希望感。",
    },
    {
        "title": "全球冰封：我打造了末日安全屋",
        "platform_id": "fanqie",
        "genre_primary": "apocalypse",
        "genre_tags": ["末日重生", "囤货百亿", "避难所", "极致利己"],
        "synopsis": "张奕在冰河末世被邻居背叛致死，重生回末日爆发前一个月，觉醒无限空间异能，掏空百亿物资打造超合金安全屋。",
        "why_benchmark": "番茄末日囤货流标杆。前三章极速完成“重生觉醒+复仇名单+囤物资爽感”，极强的情绪代入感与安全感满足。",
    },
]


async def ensure_benchmarks_seeded(session: AsyncSession) -> None:
    count = await fetch_one(session, "SELECT count(*) as c FROM benchmark_works")
    if count and count["c"] > 0:
        return
    for b in BENCHMARK_SEEDS:
        await session.execute(
            text(
                """
                INSERT INTO benchmark_works
                    (title, platform_id, genre_primary, genre_tags, synopsis, why_benchmark, is_active)
                VALUES
                    (:title, :pid, :genre, :tags, :synopsis, :why, TRUE)
                ON CONFLICT (platform_id, title) DO NOTHING
                """
            ),
            {
                "title": b["title"],
                "pid": b["platform_id"],
                "genre": b["genre_primary"],
                "tags": b["genre_tags"],
                "synopsis": b["synopsis"],
                "why": b["why_benchmark"],
            },
        )
    await session.commit()


async def list_benchmarks(
    session: AsyncSession, platform_id: str | None = None, genre_primary: str | None = None
) -> list[dict[str, Any]]:
    await ensure_benchmarks_seeded(session)
    sql = "SELECT * FROM benchmark_works WHERE is_active = TRUE"
    params: dict[str, Any] = {}
    if platform_id:
        sql += " AND platform_id = :platform_id"
        params["platform_id"] = platform_id
    if genre_primary:
        sql += " AND genre_primary = :genre_primary"
        params["genre_primary"] = genre_primary
    sql += " ORDER BY created_at"
    return await fetch_all(session, sql, **params)


#: 模型偶尔会少写一个 `}`，把 `tone` 整个写进 `protagonist` 里面 —— 于是根上
#: 缺 `tone`，而 `protagonist.tone` 里躺着一份完全正确的四维数值。
#: 线上真实出现过：`OnboardingAnalyzeResponse(**data)` 直接抛 ValidationError，
#: 整个「分析想法」变成 500，作者等了 15 秒只拿到一句「服务内部错误」。
#:
#: 这不是「模型没答」，只是答错了位置。把值搬回根上是**无损**的——每一个数字
#: 都来自模型，没有任何一处是我们编的，所以它不属于「降级」，不需要打降级标记。
_TONE_HOSTS = ("protagonist", "golden_finger", "tone_profile")


def _repair_analyze_shape(data: dict[str, Any]) -> dict[str, Any]:
    """修掉「字段位置错」这一类形状漂移；真的缺字段则原样返回，交给调用方报错。"""
    if isinstance(data.get("tone"), dict):
        return data
    for host in _TONE_HOSTS:
        nested = data.get(host)
        if isinstance(nested, dict) and isinstance(nested.get("tone"), dict):
            repaired = dict(data)
            repaired["tone"] = nested["tone"]
            # 同时从原处摘掉，否则前端会把 tone 当成 protagonist 的一个字段渲染出来。
            repaired[host] = {k: v for k, v in nested.items() if k != "tone"}
            logger.info(
                "onboarding: tone was nested under %r, hoisted to root", host
            )
            return repaired
    return data


async def analyze_idea(
    session: AsyncSession,
    idea: str,
    genre_primary: str | None = None,
    platform_id: str | None = "fanqie",
    *,
    user_id: str | None = None,
) -> OnboardingAnalyzeResponse:
    prompt = f"""作为资深网络小说总编辑和爆款策划专家，请分析以下小说创意构想并输出结构化立项方案：

用户输入构想：
{idea}

平台偏好：{platform_id or '推荐最佳平台'}
题材偏好：{genre_primary or '推荐最佳题材'}

请严格按以下 JSON 格式返回分析结果（不要包含任何额外文字或markdown标记）：
{{
  "titles": ["书名1（具爆款网文吸引力）", "书名2", "书名3"],
  "suggested_genre": "流派代码（可选值：apocalypse/suspense/xianxia/scifi/time_loop/light_comedy）",
  "suggested_platform": "fanqie 或 qidian",
  "platform_fit_reason": "推荐该平台的商业化理由与受众匹配分析",
  "golden_finger": {{
    "name": "金手指/系统/外挂名称",
    "mechanism": "核心运转逻辑与收益规则",
    "cost": "使用代价或升级限制",
    "visual_cue": "主角获得收益时的视觉/听觉反馈（如系统提示框、金光涌动）"
  }},
  "selling_points": [
    "核心爽点1（如极致反差打脸）",
    "核心爽点2（如无限暴击收益）",
    "核心爽点3（如隐藏身份揭晓）"
  ],
  "protagonist": {{
    "name": "主角姓名",
    "identity": "表面身份",
    "core_desire": "核心欲望（最想做成什么）",
    "core_fear": "核心恐惧（最怕发生什么）",
    "personality": ["性格标签1", "标签2", "标签3"]
  }},
  "tone": {{
    "humor": 0.4,
    "suspense": 0.6,
    "darkness": 0.4,
    "passion": 0.8
  }}
}}"""

    messages = [
        {"role": "system", "content": "你是一位网文商业策划专家。输出必须是严格合法的单层JSON。"},
        {"role": "user", "content": prompt},
    ]

    res = await model_gateway.chat_completion(
        node="onboarding",
        messages=messages,
        session=session,
        user_id=user_id,
        prompt_template="onboarding_analyze",
        prompt_version="v1",
        temperature=0.7,
        max_tokens=1500,
        response_format={"type": "json_object"},
    )
    await _commit_usage(session)

    data = _payload(res, "titles")
    if data is None:
        if not _is_simulated(res):
            # 真实 provider 没给出可用 JSON：报错让作者重试，不拿模板冒充模型方案。
            raise _model_output_error("立项分析")
        # provider=fake：离线演示与测试专用，没有模型，只能用确定性模板。
        target_genre = genre_primary or "apocalypse"
        target_plat = platform_id or "fanqie"
        data = {
            "titles": [
                f"我在{target_genre}世界搞研发",
                "开局觉醒神级词条",
                "深渊降临：我有一座避难所",
            ],
            "suggested_genre": target_genre,
            "suggested_platform": target_plat,
            "platform_fit_reason": "适合番茄快节奏下沉受众，主打前三章极速打脸与即时奖励反馈。"
            if target_plat == "fanqie"
            else "适合起点深度读者，侧重严密设定与世界观沉浸感。",
            "golden_finger": {
                "name": "万物解析之眼",
                "mechanism": "可洞悉一切物品、功法和怪物的底层词条并强行重铸",
                "cost": "消耗精神力与稀有源矿",
                "visual_cue": "视网膜浮现淡金色的数据流浮标",
            },
            "selling_points": [
                "信息差碾压：利用解析洞察看穿对手一切暗桩与杀招",
                "暴利改造：将凡铁垃圾重铸为传世神品震惊四座",
                "隐藏大佬：表面是杂役/维修工，背地里是主宰全局的神级机修师",
            ],
            "protagonist": {
                "name": "陆玄",
                "identity": "底层低级维修杂役",
                "core_desire": "摆脱寄人篱下的危机，筑造属于自己的绝对安全领域",
                "core_fear": "秘密暴露被宗门/财阀解剖成为实验品",
                "personality": ["冷静缜密", "杀伐决断", "不圣母"],
            },
            "tone": {"humor": 0.3, "suspense": 0.7, "darkness": 0.4, "passion": 0.8},
        }

    # 校验而不是裸构造：`OnboardingAnalyzeResponse(**data)` 在模型少给一个字段时
    # 抛的是 pydantic ValidationError，落到全局 handler 就是 500「服务内部错误」。
    # 此时什么都没写库，属于「可以失败但必须说清楚」的一步，用 422 把缺了哪些
    # 字段告诉作者，让他重试——而不是把一句「服务内部错误」丢给他。
    return _validated(
        OnboardingAnalyzeResponse, _repair_analyze_shape(data), label="立项分析"
    )


#: 曾经写进 market-fit 骨架的「字段说明」。模型会把它们当正文逐字照抄 ——
#: 与 ADR-020 修世界观时是同一类错误，当时漏了这个函数。清单留作回声检测。
_MARKET_ECHO_MARKERS = (
    "前三章节奏安排与核心冲突爆发节奏建议",
    "爽点兑现周期建议",
    "读者最讨厌的毒点",
    "避坑预警1",
    "避坑预警2",
    "避坑预警3",
    "商业化提升建议1",
    "商业化提升建议2",
)

#: 题材的近邻。同题材没有标杆时退一步找「节奏可迁移」的题材，
#: 而不是 `LIMIT 1` 随便抓一条 —— 末世书被对标《诡秘之主》就是这么来的。
_GENRE_NEIGHBORS: dict[str, tuple[str, ...]] = {
    "time_loop": ("suspense", "scifi"),
    "infinite_flow": ("time_loop", "suspense"),
    "apocalypse": ("scifi", "suspense"),
    "scifi": ("apocalypse", "suspense"),
    "suspense": ("time_loop", "scifi"),
    "xianxia": ("xuanhuan", "hot_blooded"),
    "xuanhuan": ("xianxia", "hot_blooded"),
    "hot_blooded": ("xuanhuan", "urban"),
    "urban": ("hot_blooded", "romance"),
    "romance": ("urban",),
    "game": ("scifi", "xuanhuan"),
}


#: 题材的「节奏信号词」。同平台近题材里可能有好几本（起点 suspense 就有三本），
#: 光靠 `created_at` 排序会让末世书对标到《诡秘之主》。这里按信号词命中数排序，
#: 把「循环/时间/轮回」这类真正可迁移的节奏挑出来。
_GENRE_SIGNAL_TAGS: dict[str, tuple[str, ...]] = {
    "time_loop": ("循环", "时间", "轮回", "重置", "读档", "无限流", "规则", "智斗", "复盘"),
    "infinite_flow": ("无限流", "轮回", "副本", "规则", "智斗"),
    "apocalypse": ("末世", "末日", "灾变", "丧尸", "幸存", "囤", "废土", "安全屋"),
    "scifi": ("科幻", "探索", "世界观", "文明", "深海", "星"),
    "suspense": ("悬疑", "克苏鲁", "神秘", "调查", "序列", "真相"),
    "xianxia": ("修真", "修仙", "凡人流", "宗门", "境界"),
    "xuanhuan": ("玄幻", "血脉", "斗气", "异界"),
    "urban": ("都市", "职场", "异能", "重生"),
    "romance": ("言情", "甜宠", "追妻", "双向"),
}


def _benchmark_affinity(row: dict[str, Any], genre_primary: str) -> int:
    """候选标杆与本书题材的信号词重合数（确定性，便于测试）。"""
    tags = " ".join(
        [
            str(row.get("title") or ""),
            " ".join(row.get("genre_tags") or []),
            str(row.get("synopsis") or ""),
            str(row.get("why_benchmark") or ""),
        ]
    )
    return sum(1 for word in _GENRE_SIGNAL_TAGS.get(genre_primary, ()) if word in tags)


async def _pick_benchmark(
    session: AsyncSession,
    *,
    platform_id: str,
    genre_primary: str,
    benchmark_work_id: str | None,
) -> tuple[dict[str, Any] | None, str]:
    """按「越像越好」的顺序挑标杆，并回报匹配程度。

    每一步都带 `ORDER BY`：没有排序的 `LIMIT 1` 取到哪一行由执行计划决定，
    同一本书两次打开可能对标到不同作品。
    """
    if benchmark_work_id:
        row = await fetch_one(
            session,
            "SELECT * FROM benchmark_works WHERE id = :bid AND is_active = TRUE",
            bid=benchmark_work_id,
        )
        if row:
            return row, "author"

    exact = await fetch_one(
        session,
        "SELECT * FROM benchmark_works WHERE is_active = TRUE "
        "AND platform_id = :p AND genre_primary = :g ORDER BY created_at, title LIMIT 1",
        p=platform_id,
        g=genre_primary,
    )
    if exact:
        return exact, "exact"

    neighbors = _GENRE_NEIGHBORS.get(genre_primary, ())

    # 同平台近题材：平台节奏规范一致，只差题材。按信号词命中数排序，
    # 命中为 0 的一律排在后面，交给下一级。
    if neighbors:
        rows = await fetch_all(
            session,
            "SELECT * FROM benchmark_works WHERE is_active = TRUE "
            "AND platform_id = :p "
            "AND genre_primary = ANY(string_to_array(:genres, ',')) "
            "ORDER BY created_at, title",
            p=platform_id,
            genres=",".join(neighbors),
        )
        if rows:
            ranked = sorted(rows, key=lambda r: -_benchmark_affinity(r, genre_primary))
            if _benchmark_affinity(ranked[0], genre_primary) > 0:
                return ranked[0], "platform_other_genre"

    # 跨平台同题材：节奏规范可能不同，但题材经验直接可用。
    same_genre = await fetch_one(
        session,
        "SELECT * FROM benchmark_works WHERE is_active = TRUE AND genre_primary = :g "
        "ORDER BY (platform_id = :p) DESC, created_at, title LIMIT 1",
        p=platform_id,
        g=genre_primary,
    )
    if same_genre:
        return same_genre, "genre_cross_platform"

    if neighbors:
        rows = await fetch_all(
            session,
            "SELECT * FROM benchmark_works WHERE is_active = TRUE "
            "AND genre_primary = ANY(string_to_array(:genres, ',')) "
            "ORDER BY created_at, title",
            genres=",".join(neighbors),
        )
        if rows:
            ranked = sorted(rows, key=lambda r: -_benchmark_affinity(r, genre_primary))
            return ranked[0], "any"

    any_row = await fetch_one(
        session,
        "SELECT * FROM benchmark_works WHERE is_active = TRUE ORDER BY created_at, title LIMIT 1",
    )
    return any_row, "any"


def _market_fit_prompt(
    *,
    idea_summary: str,
    genre_primary: str,
    platform_id: str,
    bench_title: str,
    bench_why: str,
    match: str,
) -> str:
    if match in {"author", "exact"}:
        borrow_rule = (
            f"这本书与《{bench_title}》同属 {genre_primary}，可以借鉴它的节奏结构与爽点密度。"
        )
    else:
        borrow_rule = (
            f"注意：《{bench_title}》与本书题材并不相同（它是 {genre_primary} 的近邻），"
            "**只借它的节奏结构与爽点密度**，严禁套用它的设定、名词、金手指或世界规则"
            "（序列、魔药、途径、塔罗会这类专有名词一律不许出现）。"
        )

    return f"""你是网文商业化审查专家。下面是一本**具体作品**的构思，请针对它给出可执行的节奏方案，输出纯合法 JSON。

【本书构思】
{idea_summary}

【目标平台】{platform_id}
【主分类】{genre_primary}
【参考标杆】《{bench_title}》—— 它的可取之处：{bench_why}
{borrow_rule}

【硬要求，逐条满足】
1. pace_advice：必须分别写清第 1、2、3 章各发生什么（谁做了什么、冲突是什么、章末钩子是什么），
   全文不少于 120 字。禁止出现「建议」「例如」「安排与」「爆发节奏」这类空话套话。
2. payoff_cycle：必须给出**具体章距数字**，形如「小爽点每 2 章一次（如：…），大高潮每 6 章一次（如：…）」，
   全文不少于 40 字。
3. toxic_warnings：恰好 3 条，每条不少于 25 字，必须点到**本书**的具体人物、设定或能力代价
   （例如「回溯的代价若只是疲惫，读者会失去紧张感」），三条之间不许重复。
4. innovation_score：0-100 的整数，必须与你在 pace_advice 里的判断一致；判断偏保守就不要给高分。
5. suggestions：恰好 2 条，每条不少于 20 字，必须是**可直接执行的动作**（改第几章、加什么、删什么）。
6. 输出中禁止出现尖括号占位符、禁止出现「预警1」「建议1」这类编号词、禁止照抄本提示里的任何一句话。

【输出结构（字段名固定，值必须是你为这本书写的内容）】
{{
  "benchmark_title": "<对标作品名>",
  "pace_advice": "<第1章…第2章…第3章…>",
  "payoff_cycle": "<小爽点每 N 章一次…大高潮每 M 章一次…>",
  "toxic_warnings": ["<针对本书的具体毒点1>", "<具体毒点2>", "<具体毒点3>"],
  "innovation_score": <0-100 的整数>,
  "suggestions": ["<可执行动作1>", "<可执行动作2>"]
}}"""


async def _commit_usage(session: AsyncSession | None) -> None:
    """把 `usage_records` 那一行落盘。

    路由的 `get_session` 不 commit，关闭时未提交的写入会被回滚 —— 开书向导
    这四个调用以前因此完全没记账（成本看板永远是 0）。
    """
    if session is None:
        return
    try:
        await session.commit()
    except Exception:  # noqa: BLE001 - 记账失败不能拖垮主流程
        await session.rollback()


async def _market_fit_attempt(
    messages: list[dict[str, str]],
    *,
    session: AsyncSession | None = None,
    user_id: str | None = None,
) -> GatewayResponse:
    res = await model_gateway.chat_completion(
        node="onboarding",
        messages=messages,
        session=session,
        user_id=user_id,
        prompt_template="onboarding_market_fit",
        prompt_version="v2",
        temperature=0.4,
        max_tokens=2600,
        response_format={"type": "json_object"},
    )
    await _commit_usage(session)
    return res


def _market_fit_problems(data: dict[str, Any], *, genre_primary: str) -> list[str]:
    """确定性自检：空列表 = 干净；非空 = 需要定向重试。

    只做字符串与类型判定，不调模型，所以可复现、可写测试。
    """
    problems: list[str] = []
    blob = json_dumps(data)
    for marker in _MARKET_ECHO_MARKERS:
        if marker in blob:
            problems.append(f"出现了骨架示例值「{marker}」，必须换成这本书自己的内容")
    if "<" in blob or ">" in blob or "占位" in blob:
        problems.append("输出里仍有未替换的占位符")

    pace = str(data.get("pace_advice") or "").strip()
    if len(pace) < 40:
        problems.append("pace_advice 太短：必须逐章写清第 1/2/3 章各发生什么，不少于 120 字")

    payoff = str(data.get("payoff_cycle") or "").strip()
    if len(payoff) < 12:
        problems.append("payoff_cycle 太短：必须写出小爽点与大高潮各自的章距")
    elif not any(ch.isdigit() for ch in payoff):
        problems.append("payoff_cycle 缺少具体章距数字（形如「每 2 章一次」）")

    warnings = [str(w).strip() for w in (data.get("toxic_warnings") or [])]
    warnings = [w for w in warnings if w]
    if len(warnings) < 3:
        problems.append("toxic_warnings 少于 3 条")
    if len(set(warnings)) != len(warnings):
        problems.append("toxic_warnings 有重复条目")
    short = [w for w in warnings if len(w) < 8]
    if short:
        problems.append(f"毒点太笼统（「{short[0][:12]}」），必须点到具体人物/设定/代价")

    score = data.get("innovation_score")
    if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 100:
        problems.append("innovation_score 必须是 0-100 的整数")

    suggestions = [str(s).strip() for s in (data.get("suggestions") or []) if str(s).strip()]
    if len(suggestions) < 2:
        problems.append("suggestions 少于 2 条")

    return problems


#: 模型不可用时的题材兜底。刻意按题材分开：通用模板读起来像"任何一本书"，
#: 作者会误以为那是针对自己这本书的判断。
_MARKET_FALLBACKS: dict[str, dict[str, Any]] = {
    "time_loop": {
        "pace_advice": (
            "第1章：把「循环触发点」与「失去什么」一次交代完，章末让主角第一次回溯失败；"
            "第2章：第二次循环，主角带着记忆试错，用一次小胜证明记忆是唯一筹码，章末发现循环有代价；"
            "第3章：主角主动设计第三次循环，用信息差拿下第一个实质进展，章末抛出「循环次数有限」。"
        ),
        "payoff_cycle": (
            "小爽点每 2 章一次（用先知信息躲过一次必死局），"
            "大高潮每 6-8 章一次（改写一次既定死亡或揭开一层末世真相）。"
        ),
        "toxic_warnings": [
            "回溯不能没有代价，否则读者失去紧张感：每次循环必须付出记忆、身体或他人的命运。",
            "同一段剧情重复叙述会劝退：每次循环必须带来信息增量（新线索、新视角或新人物）。",
            "靠读档无限试错会让冲突归零：必须设硬上限（次数或时间窗），并让主角知道上限存在。",
        ],
        "suggestions": [
            "第 2 章就安排一次「用记忆换来的小胜」，让读者尽早确认回溯是有回报的。",
            "给循环加一个可见计数器（手表刻度或剩余次数），把抽象压力变成可数的倒计时。",
        ],
    },
    "apocalypse": {
        "pace_advice": (
            "第1章：末世在具体场景里爆发，主角失去第一个重要的东西，章末拿到底牌；"
            "第2章：第一次用底牌换生存资源，同时暴露它的代价；"
            "第3章：遇到第一个「人比灾变更危险」的选择，立住主角的行事准则。"
        ),
        "payoff_cycle": (
            "小爽点每 1-2 章一次（资源到手或当场打脸），"
            "大高潮每 5-7 章一次（据点保卫战或势力正面冲突）。"
        ),
        "toxic_warnings": [
            "主角长期挨打不还手是最大劝退点：受挫必须换来算计或底牌，不能只是憋屈。",
            "圣母式救助敌对者会直接崩人设：善意要有边界，且必须付出可见代价。",
            "金手指无代价会造成物资与战力双通胀：明确写出消耗规则，并让它在关键时刻不够用。",
        ],
        "suggestions": [
            "第 1 章结尾给一个「反向利用现有规则」的小操作，先立住主角的脑子。",
            "给底牌设一条明确消耗规则，并在第 2 章就让它用掉一次，让读者知道不是无限的。",
        ],
    },
    "suspense": {
        "pace_advice": (
            "第1章：抛出一个无法用常理解释的异常，主角被迫介入，章末出现第一个具体物证；"
            "第2章：调查得到「错误但合理」的答案，读者与主角一起被骗；"
            "第3章：推翻这个答案，章末让读者意识到危险来自内部。"
        ),
        "payoff_cycle": (
            "小爽点每 2 章一次（解开一个小谜或识破一次谎言），"
            "大高潮每 8 章一次（真相翻面，读者对前文的认知被重写）。"
        ),
        "toxic_warnings": [
            "谜面拖太久不给进展会让读者弃书：每 2 章必须交付一个阶段性答案。",
            "靠巧合推进是硬伤：关键转折必须由前文已埋的线索或人物动机支撑。",
            "伏笔给了不回收会失去信任：每个悬念都要有明确的回收章，宁少勿滥。",
        ],
        "suggestions": [
            "每章末尾留一个具体物证（照片、录音、伤痕），而不是一句抽象的疑问。",
            "给主线谜题设一个可见的倒计时，把「迟早要查清」变成「只剩几天」。",
        ],
    },
    "xianxia": {
        "pace_advice": (
            "第1章：主角处在资源链最底层，被一条具体规则压住，章末得到外挂；"
            "第2章：第一次用外挂换来第一份资源，同时暴露被觊觎的风险；"
            "第3章：在小规模冲突中立威，章末引来更高一层的注意。"
        ),
        "payoff_cycle": (
            "小爽点每 1-2 章一次（越阶取胜或当众打脸），"
            "大高潮每 10 章一次（宗门大比、秘境夺宝或势力清算）。"
        ),
        "toxic_warnings": [
            "前期憋屈过久会流失读者：第一次受挫后必须尽快给出反击或转机。",
            "战力通胀会毁掉爽感：每次跃升都要有代价与新的天花板，不能一路平推。",
            "配角工具人化会让世界变薄：关键配角要有自己的目标，且会与主角冲突。",
        ],
        "suggestions": [
            "第一次越阶取胜必须付出可见代价（受伤、暴露底牌或欠下人情）。",
            "给外挂设冷却或消耗，并让它在第 3 章的危机里刚好不够用一次。",
        ],
    },
    "_default": {
        "pace_advice": (
            "第1章：把主角的处境与不公具体化到一个可感的场景，章末出现转折；"
            "第2章：第一次用新能力解决问题，同时展示它的代价；"
            "第3章：引来第一个真正的对手，章末留下一个更大的局。"
        ),
        "payoff_cycle": (
            "小爽点每 1-2 章一次（小规模胜利或当场反击），"
            "大高潮每 5-8 章一次（正面冲突与阶段性目标达成）。"
        ),
        "toxic_warnings": [
            "主角动机模糊会让读者无法代入：开篇就要写清他具体想要什么、怕失去什么。",
            "反派降智会让爽感贬值：对手必须做一件聪明且有效的事，主角的胜利才有分量。",
            "支线喧宾夺主会稀释主线：每 3 章必须回到核心冲突上，支线只为核心服务。",
        ],
        "suggestions": [
            "第 1 章给一个具体可感的损失（钱、尊严、亲人），不要用抽象的「处境艰难」。",
            "让反派在第 3 章做一件真正有效的事，把主角逼到必须改变策略。",
        ],
    },
}


def _fallback_market_fit(
    *, genre_primary: str, bench_title: str, match: str
) -> OnboardingMarketFitResponse:
    """模型没给出可用结果时的兜底：按题材给建议，并显式标记为兜底。

    `innovation_score=None` 是刻意的 —— 没有模型判断时不给分数，
    否则界面上的「85 分」会变成一个凭空出现的权威数字。
    """
    tpl = _MARKET_FALLBACKS.get(genre_primary) or _MARKET_FALLBACKS["_default"]
    return OnboardingMarketFitResponse(
        benchmark_title=bench_title,
        pace_advice=tpl["pace_advice"],
        payoff_cycle=tpl["payoff_cycle"],
        toxic_warnings=list(tpl["toxic_warnings"]),
        innovation_score=None,
        suggestions=list(tpl["suggestions"]),
        benchmark_match=match,
        degraded=True,
    )


async def evaluate_market_fit(
    session: AsyncSession,
    idea_summary: str,
    genre_primary: str,
    platform_id: str,
    benchmark_work_id: str | None = None,
    *,
    user_id: str | None = None,
) -> OnboardingMarketFitResponse:
    await ensure_benchmarks_seeded(session)
    benchmark, match = await _pick_benchmark(
        session,
        platform_id=platform_id,
        genre_primary=genre_primary,
        benchmark_work_id=benchmark_work_id,
    )
    bench_title = (benchmark or {}).get("title") or "同类热门商业小说"
    bench_why = (benchmark or {}).get("why_benchmark") or "黄金前三章与高密度爽点"

    prompt = _market_fit_prompt(
        idea_summary=idea_summary,
        genre_primary=genre_primary,
        platform_id=platform_id,
        bench_title=bench_title,
        bench_why=bench_why,
        match=match,
    )
    messages = [
        {"role": "system", "content": "你是网文商业化审查专家。必须输出纯合法JSON。"},
        {"role": "user", "content": prompt},
    ]

    res = await _market_fit_attempt(messages, session=session, user_id=user_id)
    data = _payload(res, "pace_advice")
    problems = (
        _market_fit_problems(data, genre_primary=genre_primary)
        if data
        else ["输出不是合法 JSON（常见原因是写太长被截断），请更紧凑地输出完整 JSON"]
    )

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
        retried_res = await _market_fit_attempt(messages, session=session, user_id=user_id)
        retried = _payload(retried_res, "pace_advice")
        if retried and not _market_fit_problems(retried, genre_primary=genre_primary):
            res, data = retried_res, retried

    if data and not _market_fit_problems(data, genre_primary=genre_primary):
        payload = dict(data)
        payload.setdefault("benchmark_title", bench_title)
        payload.setdefault("suggestions", [])
        payload["benchmark_match"] = match
        payload["degraded"] = False
        return _validated(
            OnboardingMarketFitResponse, payload, label="商业对标建议"
        )

    if _is_simulated(res):
        # 只有 provider=fake（没有模型）才允许用模板；真实 provider 一律报错重试。
        return _fallback_market_fit(
            genre_primary=genre_primary, bench_title=bench_title, match=match
        )

    raise _model_output_error(
        "商业对标建议",
        _market_fit_problems(data, genre_primary=genre_primary)
        if data
        else problems,
    )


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
            "本题材自带力量阶梯：给 4-6 个由低到高的层级，用本题材的词汇"
            "（境界/序列/等级/权限/改造度皆可），每级必须写清「能做什么、不能做什么」，"
            "最高层要留下明确的能力天花板。"
        )
    return (
        "本题材**没有修炼等级**，严禁编造境界阶梯。power_system.name 写这本书真正的"
        "「力量来源/能力规则」名称（例如「时之表盘回溯规则」），description 写清触发条件、"
        "代价与硬上限；levels 给 3-4 个「规则层级」——指能力随剧情解锁的阶段性变化，"
        "不是修为境界。禁止出现「境界/灵脉/灵气/宗门/丹药/淬体/筑基/功法」等修仙词。"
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
                f"本题材（{genre_primary}）不该出现修仙词汇：{'、'.join(hits)}；"
                "请改用本题材的力量来源（如时间回溯的代价、末世资源的稀缺性）"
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
        messages=messages,
        session=session,
        user_id=user_id,
        prompt_template="onboarding_bible",
        prompt_version="v2",
        temperature=0.7,
        max_tokens=2000,
        response_format={"type": "json_object"},
    )
    await _commit_usage(session)
    return res


def _fallback_bible(genre_primary: str, protagonist_name: str | None) -> OnboardingBibleResponse:
    """模型不可用时的兜底。

    兜底也必须与题材匹配：旧版本在这里写死修仙模板，一本末世书在 JSON 解析失败
    时会直接拿到「青云宗 / 灵脉序列」，比生成失败更糟。
    """
    pname = protagonist_name or "主角"

    if genre_primary in _LADDER_GENRES:
        return OnboardingBibleResponse(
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
        return OnboardingBibleResponse(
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

    return OnboardingBibleResponse(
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
    user_id: str | None = None,
) -> OnboardingBibleResponse:
    prompt = f"""请为网络小说《{title}》构建世界观设定集（World Bible）和核心人物档案：

基本信息：
- 题材：{genre_primary}
- 平台：{platform_id}
- 创意核心：{seed_idea}
- 金手指：{json_dumps(golden_finger) if golden_finger else '自定'}
- 主角预设名：{protagonist_name or '主角'}

【硬性要求，违反任何一条都算失败】
1. 下面的 JSON 只是**字段结构**。所有尖括号 <...> 都是占位符，必须替换成这本书
   的具体内容，禁止把占位符或其中的说明文字原样输出。
2. 所有角色都必须从「创意核心」里长出来。创意核心中出现过的人物（尤其是那个为
   主角牺牲的好友）必须出现在 characters 里，其 core_desire / core_fear 必须与
   创意核心直接相关。
3. 角色姓名必须是这本书自己的具体姓名，不得使用占位名或任何通用网文姓名；也不得
   把与本题材无关的设定（别的题材的家族恩怨、门派、丹药之类）塞进来。
4. power_system 必须与题材匹配：{_power_system_guidance(genre_primary)}
5. hidden_truth 与 power_system 不得互相矛盾：若真相说「生路不是变强」，体系就不能
   只是一条纯升级阶梯。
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
    {{"name": "<势力2名称>", "stance": "敌对/剥削者", "motto": "<该势力的利益诉求>", "strength": "<核心底蕴>"}},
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
      "name": "<配角姓名：优先取创意核心里已出现的人物，例如那位牺牲的好友>",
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
        return _validated(OnboardingBibleResponse, data, label="世界观圣经")

    if _is_simulated(res):
        # 只有 provider=fake（没有模型）才允许用模板；真实 provider 一律报错重试。
        return _fallback_bible(genre_primary, protagonist_name)

    raise _model_output_error(
        "世界观圣经",
        _bible_problems(data, genre_primary) if data else None,
    )


#: Beat 弧线模板。`length.beat_plan()` 给出每章该有几个 Beat，这里按数量
#: 从弧线上等距取样，保证首拍是 setup、收尾是 cliffhanger，中间夹着反转与高潮。
_BEAT_ARC: tuple[tuple[str, str], ...] = (
    ("setup", "交代处境与代价，让读者立刻知道主角这一步要失去什么"),
    ("dialogue", "与对手或同伴交涉，试探彼此底线"),
    ("action", "对手先动手，压力升级，主角被逼到角落"),
    ("reflection", "盘点手上的牌，确认这一步必须拿到的结果"),
    ("twist", "底牌或金手指首次显形，局势第一次反转"),
    ("action", "借新能力反击，兑现第一波爽点"),
    ("dialogue", "把关键信息或人物关系摆上台面"),
    ("climax", "本章最强冲突正面碰撞，胜负分明"),
    ("reflection", "代价与隐患浮现，主角重新校准目标"),
    ("action", "追击或收尾，把战果落实成可见的利益"),
    ("climax", "余波中的第二次交锋，压住反扑"),
    ("cliffhanger", "钩子落地，更大的威胁或秘密探出头"),
)

#: 黄金前三章的手写模板。既当 Planner prompt 的结构样例，也当模型不可用时的
#: 兜底大纲 —— 两条路径共用一份数据，就不会出现「样例 3 拍、兜底 4 拍」的漂移。
_PLAN_CHAPTERS: tuple[dict[str, Any], ...] = (
    {
        "chapter_no": 1,
        "title": "第1章：生死契与生锈的剑",
        "title_hint": "第1章标题（紧扣危机与金手指）",
        "goal_text": "在执法堂逼迫签下死契前寻得生路",
        "conflict": "赵寒爪牙索要保护费并欲将主角推入矿坑当替死鬼",
        "hook_text": "掌心突然泛起金芒，眼前的生锈铁剑浮现出一行逆天词条……",
        "location_name": "青云宗黑石矿坊",
        "scene_goal": "扛住威压，等待变数",
        "scene_conflict": "执法堂恶仆逼近",
        "scene_summary": "主角被逼到矿脉死角，绝境中觉醒金手指",
        "moments": (
            ("setup", "矿坊恶劣环境，主角咳血面临被献祭"),
            ("action", "恶仆狞笑着拔刀，主角命悬一线"),
            ("twist", "掌心金光骤现，万物解析洞穿恶仆致命破绽"),
            ("cliffhanger", "解析出恶仆背后另有主使，主角决定顺这条线查下去"),
        ),
    },
    {
        "chapter_no": 2,
        "title": "第2章：逆转词条，第一桶金",
        "title_hint": "第2章标题（验证能力、拿到第一批资源）",
        "goal_text": "解析废料，完成初次修为跃迁",
        "conflict": "体魄虚弱，必须在三日内凑齐开脉丹",
        "hook_text": "暗市掌柜看着手中的绝品灵符，眼神骤变：'小兄弟，这究竟出自哪位大师之手？'",
        "location_name": "废弃柴房",
        "scene_goal": "闭关重铸",
        "scene_conflict": "时间紧迫，门外盘查不断",
        "scene_summary": "主角用废铁残渣重铸出无暇灵刃，实力大涨",
        "moments": (
            ("dialogue", "外部盘查，主角暗中掩饰"),
            ("action", "灵能入体，经脉轰鸣连开两窍"),
            ("reflection", "经脉隐患浮现，主角确认必须先弄到开脉丹"),
            ("cliffhanger", "暗市掌柜看出灵符来历，态度骤变"),
        ),
    },
    {
        "chapter_no": 3,
        "title": "第3章：当众掌掴，全场死寂！",
        "title_hint": "第3章标题（公开打脸，兑现爽点）",
        "goal_text": "在坊市公开立威，彻底打掉爪牙",
        "conflict": "恶仆再次带着人马堵门，试图霸占主角摊位",
        "hook_text": "人群外，一道身披月白斗篷的清冷倩影悄然停下脚步……",
        "location_name": "青云宗外门坊市街口",
        "scene_goal": "雷霆反击，震慑宵小",
        "scene_conflict": "恶仆嚣张跋扈拔刀相向",
        "scene_summary": "主角空手入白刃，一巴掌抽碎恶仆满嘴牙，展现绝对实力",
        "moments": (
            ("setup", "坊市围满看热闹的杂役与外门弟子"),
            ("action", "主角正面迎击，压住场面"),
            ("climax", "主角残影掠出，一招制敌干脆利落"),
            ("cliffhanger", "打掉走狗，引来更强执事的暗中窥探"),
        ),
    },
)


#: 非阶梯题材（末世/时间循环/悬疑/都市/言情…）的前三章模板。结构与
#: `_PLAN_CHAPTERS` 完全一致，只是内容换成本题材的处境——它既当 Planner 的
#: 结构样例，也当兜底大纲，所以不能带任何修仙名词。
_PLAN_CHAPTERS_NEUTRAL: tuple[dict[str, Any], ...] = (
    {
        "chapter_no": 1,
        "title": "第1章：第一百次死亡",
        "title_hint": "第1章标题（紧扣危机与金手指首次显形）",
        "goal_text": "在封锁线合拢前活到天亮",
        "conflict": "好友为掩护主角被拖走，主角只剩一次机会",
        "hook_text": "表盘指针逆跳，眼前的废墟开始倒退——他回到了三分钟前。",
        "location_name": "城郊便利店废墟",
        "scene_goal": "活下去，弄清手里这块表是什么",
        "scene_conflict": "围拢过来的东西越来越多，出口被堵死",
        "scene_summary": "主角在绝境中触发回溯，第一次看见时间倒流",
        "moments": (
            ("setup", "断电的便利店，主角与好友清点仅剩的补给"),
            ("action", "成群的东西撞碎玻璃，退路被截断"),
            ("twist", "表盘逆转，世界倒退三分钟，主角保留了记忆"),
            ("cliffhanger", "他冲出去救人，却发现好友的位置变了"),
        ),
    },
    {
        "chapter_no": 2,
        "title": "第2章：读档的代价",
        "title_hint": "第2章标题（验证规则、付出代价）",
        "goal_text": "摸清回溯的触发条件与代价",
        "conflict": "每次回溯都在消耗精神，第二次开始出现幻觉",
        "hook_text": "第三次回溯后，他看见另一个自己站在街角，正冷冷地看着他。",
        "location_name": "地下车库临时据点",
        "scene_goal": "用有限次数把规则试出来",
        "scene_conflict": "精神濒临崩溃，判断开始失真",
        "scene_summary": "主角反复小范围回溯做实验，代价逐渐显形",
        "moments": (
            ("dialogue", "与据点里的幸存者交换情报，隐瞒自己的能力"),
            ("action", "两次短距回溯，救下不该死的人"),
            ("reflection", "记录代价：幻听、手抖、记忆出现空洞"),
            ("cliffhanger", "幻觉里的「另一个自己」开口说了话"),
        ),
    },
    {
        "chapter_no": 3,
        "title": "第3章：救不回来的人",
        "title_hint": "第3章标题（第一次兑现与第一次失败）",
        "goal_text": "把好友从封锁区带出来",
        "conflict": "换遍所有路线，好友都会在同一时刻死亡",
        "hook_text": "好友咽气前说了一句他从没听过的话：「你已经试过十七次了。」",
        "location_name": "封锁线检查站",
        "scene_goal": "强行突破，抢在「既定时刻」之前",
        "scene_conflict": "武装岗哨与尸群同时压上来",
        "scene_summary": "主角倾尽代价完成一次成功突围，却仍救不回那个人",
        "moments": (
            ("setup", "检查站的探照灯扫过，倒计时开始"),
            ("action", "主角带队强冲，付出第一个人手"),
            ("climax", "他抱着好友冲过封锁线，对方却已无呼吸"),
            ("cliffhanger", "好友临终那句话，说明有人一直在数他的次数"),
        ),
    },
)


def _beat_skeleton(beat_count: int) -> list[dict[str, Any]]:
    """按 Beat 数量从弧线上等距取样，首拍 setup、收尾 cliffhanger。"""
    count = max(1, min(len(_BEAT_ARC), int(beat_count)))
    if count == 1:
        indexes = [0]
    else:
        span = len(_BEAT_ARC) - 1
        indexes = [round(i * span / (count - 1)) for i in range(count)]
    return [
        {"seq": pos + 1, "beat_type": _BEAT_ARC[idx][0], "summary": _BEAT_ARC[idx][1]}
        for pos, idx in enumerate(indexes)
    ]


def _chapter_beats(beat_count: int, moments: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
    """把手写的关键节点铺进 Beat 骨架，最后一个节点固定落在收尾拍上。"""
    beats = _beat_skeleton(beat_count)
    total = len(beats)
    if not moments:
        return beats
    span = total - 1
    for i, (beat_type, summary) in enumerate(moments):
        pos = 0 if len(moments) == 1 else round(i * span / (len(moments) - 1))
        beats[min(total - 1, pos)] = {
            "seq": min(total - 1, pos) + 1,
            "beat_type": beat_type,
            "summary": summary,
        }
    return beats


def _plan_chapters(beat_count: int, *, hints: bool, genre_primary: str | None = None) -> list[dict[str, Any]]:
    """黄金前三章的章节结构，`hints` 打开时标题换成写作提示（prompt 样例用）。

    `_PLAN_CHAPTERS` 是仙侠故事，直接当样例喂给模型时，一本末世书的三章细纲也会
    长出「青云宗 / 开脉丹」。非阶梯题材改用 `_PLAN_CHAPTERS_NEUTRAL`。
    """
    template = _PLAN_CHAPTERS if genre_primary in _LADDER_GENRES else _PLAN_CHAPTERS_NEUTRAL
    chapters: list[dict[str, Any]] = []
    for ch in template:
        chapters.append(
            {
                "chapter_no": ch["chapter_no"],
                "title": ch["title_hint"] if hints else ch["title"],
                "goal_text": ch["goal_text"],
                "conflict": ch["conflict"],
                "hook_text": ch["hook_text"],
                "scenes": [
                    {
                        "seq": 1,
                        "location_name": ch["location_name"],
                        "goal_text": ch["scene_goal"],
                        "conflict": ch["scene_conflict"],
                        "summary": ch["scene_summary"],
                        "beats": _chapter_beats(beat_count, ch["moments"]),
                    }
                ],
            }
        )
    return chapters


async def _chapter_length_plan(
    session: AsyncSession, platform_id: str | None, preset: str | None
) -> dict[str, Any]:
    """平台区间 + 篇幅档位 -> 目标字数与 Beat 数量（FR-ONB-08）。"""
    profile = None
    if platform_id:
        profile = await fetch_one(
            session,
            "SELECT chapter_word_min, chapter_word_max FROM platform_profiles WHERE id = :pid",
            pid=platform_id,
        )
    return length.beat_plan(
        (profile or {}).get("chapter_word_min"),
        (profile or {}).get("chapter_word_max"),
        preset,
    )


async def _project_intent(session: AsyncSession, project_id: str | None) -> dict[str, str]:
    """FR-DIR-13：规划阶段的作者意图（草稿项目通常还没填，空值即不注入）。"""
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
    """意图块放在提示词最前面：规划师先服从作者意图，再谈套路。"""
    lines: list[str] = []
    if intent.get("author_intent"):
        lines.append(f"- 全书基调：{intent['author_intent']}")
    if intent.get("current_focus"):
        lines.append(f"- 当前聚焦：{intent['current_focus']}")
    if not lines:
        return ""
    return "\n作者意图（优先于任何通用套路与题材惯例，不得违背）：\n" + "\n".join(lines) + "\n"


def _plan_sample(beat_count: int, p_name: str, genre_primary: str) -> dict[str, Any]:
    """Planner 的结构样例。

    样例里的卷目标也要按题材写：旧版本写死「底层工坊 / 赵寒 / 外门大比 / 宗门」，
    模型照抄结构时会把仙侠设定一起抄进末世书。
    """
    if genre_primary in _LADDER_GENRES:
        volume_title = "第1卷：微末惊雷"
        volume_goal = (
            f"{p_name}在底层工坊借金手指打破死局，清算宿怨，夺取外门大比第一名震宗门。"
        )
    else:
        volume_title = "第1卷：第一百次天亮"
        volume_goal = (
            f"{p_name}靠回溯在末世里一次次试错，把救不回的人救回来，"
            "并摸到这场筛选实验的边界。"
        )
    return {
        "volume_title": volume_title,
        "volume_goal": volume_goal,
        "chapters": _plan_chapters(beat_count, hints=True, genre_primary=genre_primary),
    }


async def generate_story_plan(
    session: AsyncSession,
    title: str,
    genre_primary: str,
    platform_id: str,
    world_bible: dict[str, Any],
    characters: list[dict[str, Any]],
    length_preset: str = length.DEFAULT_PRESET,
    project_id: str | None = None,
    *,
    user_id: str | None = None,
) -> OnboardingPlanResponse:
    p_name = "主角"
    for c in characters:
        if c.get("role") == "protagonist":
            p_name = c.get("name", "主角")
            break

    # FR-ONB-08：篇幅档位决定「每章几拍」。Planner 按这个数字出细纲，Narrator
    # 的每拍字数指引和校审的字数硬校验读的是同一份计划，三处不会各说各话。
    plan = await _chapter_length_plan(session, platform_id, length_preset)
    beat_count = int(plan["beat_count"])
    # FR-DIR-13：作者意图也要进规划——否则「慢热悬疑」会在细纲阶段就被打脸爽
    # 点顶掉，等到导演台再纠正已经晚了。
    intent = await _project_intent(session, project_id)
    # 样例用缩进 JSON（不是 json_dumps）：模型要照着结构抄，键序按语义排、
    # 一行一个字段比压缩成一行更好读。
    sample = json.dumps(
        _plan_sample(beat_count, p_name, genre_primary),
        ensure_ascii=False,
        indent=2,
    )

    prompt = f"""为小说《{title}》生成第一卷大纲规划及黄金前三章（Chapter 1-3）详细细纲：
{_intent_block(intent)}
题材：{genre_primary}
平台：{platform_id}
主角：{p_name}
世界观力量体系：{world_bible.get('power_system', {}).get('name', '升级体系')}
隐藏秘密：{world_bible.get('hidden_truth', '')}

篇幅约束（硬性）：
- 每章目标 {plan['target_words']} 字，平台区间 {plan['range_min']}-{plan['range_max']} 字
- 每章必须恰好 {beat_count} 个 Beat，每个 Beat 约 {plan['beat_words']} 字
- 三章合计 {beat_count * 3} 个 Beat，不多不少

请输出严格合法 JSON，结构与下面样例完全一致（章节数与每章 Beat 数必须与样例相同）：

【硬性要求】
- 样例里的卷名、章节名、地点名、事件、人物都是**结构示例**，必须按本书的题材与
  世界观整体改写，禁止照抄其中任何一个名词。
- 所有场景、Beat 必须能追溯到上面给出的力量体系与隐藏秘密；不得出现与本题材
  无关的设定（本题材为 {genre_primary}，不得出现「宗门/灵气/丹药/功法」等修仙词）。
- 主角是 {p_name}，三章里必须出现创意核心里的关键关系人（如为他牺牲的那个人）。

样例（只学结构）：
{sample}"""

    messages = [
        {"role": "system", "content": "你是资深网文分章细纲策划师。必须输出纯合法JSON。"},
        {"role": "user", "content": prompt},
    ]

    res = await model_gateway.chat_completion(
        node="onboarding",
        messages=messages,
        session=session,
        user_id=user_id,
        prompt_template="onboarding_plan",
        prompt_version="v2",
        temperature=0.7,
        max_tokens=2500,
        response_format={"type": "json_object"},
    )
    await _commit_usage(session)

    plan_payload = _payload(res, "chapters")
    if plan_payload is not None:
        # 与 analyze 同一条规则：模型给了 JSON 但缺字段，用 422 说清楚，
        # 不要静默换成手写模板——那会把一份 90% 可用的细纲换成通用样板。
        return _validated(OnboardingPlanResponse, plan_payload, label="分章细纲")

    if not _is_simulated(res):
        raise _model_output_error("分章细纲")

    # provider=fake：没有模型，用同一份手写模板，Beat 数量同样由 preset 决定，
    # 否则兜底大纲会永远只有 3 拍，和字数硬校验打架。手写模板是固定文本，读不
    # 懂作者意图——这里不假装懂：宁可给出可用的结构，也不编造「已按意图改写」。
    sample = _plan_sample(beat_count, p_name, genre_primary)
    return OnboardingPlanResponse(
        volume_title=sample["volume_title"],
        volume_goal=sample["volume_goal"],
        chapters=_plan_chapters(beat_count, hints=False, genre_primary=genre_primary),
    )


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
                genre=payload.genre_primary,
                tags=["开局爽点", "金手指", "逆袭"],
                platform=payload.platform_id,
                tone=json_dumps(payload.tone),
                selling=json_dumps(selling_points),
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
                     selling_points)
                VALUES
                    (:uid, :title, :seed, :genre, :tags, :platform,
                     CAST(:tone AS JSONB), 'planning', 0, 1, 1,
                     CAST(:selling AS JSONB))
                RETURNING *
                """,
                uid=user_id,
                title=payload.title,
                seed=payload.seed_idea,
                genre=payload.genre_primary,
                tags=["开局爽点", "金手指", "逆袭"],
                platform=payload.platform_id,
                tone=json_dumps(payload.tone),
                selling=json_dumps(selling_points),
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

        # 2. World bible
        world_data = payload.world_bible
        await session.execute(
            text(
                """
                INSERT INTO world_bibles
                    (project_id, current_version, rules, power_system, geography, factions,
                     plugin_state, loop_policy, hidden_truth)
                VALUES
                    (:pid, 1, CAST(:rules AS JSONB), CAST(:power AS JSONB),
                     '[]'::jsonb, CAST(:factions AS JSONB),
                     '{}'::jsonb, '{"enabled": false}'::jsonb, :truth)
                """
            ),
            {
                "pid": project_id,
                "rules": json_dumps(world_data.get("world_rules") or []),
                "power": json_dumps(world_data.get("power_system") or {}),
                "factions": json_dumps(payload.factions or world_data.get("factions") or []),
                "truth": world_data.get("hidden_truth") or "世界的深层秘密",
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO world_bible_versions
                    (project_id, version, snapshot, change_reason, created_by)
                VALUES (:pid, 1, CAST(:snapshot AS JSONB), 'Onboarding Wizard setup', :uid)
                """
            ),
            {"pid": project_id, "snapshot": json_dumps(world_data), "uid": user_id},
        )

        # 3. Characters
        char_id_map: dict[str, str] = {}
        protagonist_id: str | None = None
        for c in payload.characters:
            c_name = c.get("name", "未命名")
            c_role = c.get("role", "supporting")
            res = await session.execute(
                text(
                    """
                    INSERT INTO characters
                        (project_id, name, role, core_desire, core_fear, flaw, traits,
                         speech_style, status, current_goal, emotion, power_state)
                    VALUES
                        (:pid, :name, :role, :desire, :fear, :flaw, :traits,
                         :speech, 'alive', :goal, 'calm', CAST(:power AS JSONB))
                    RETURNING id

                    """
                ),
                {
                    "pid": project_id,
                    "name": c_name,
                    "role": c_role,
                    "desire": c.get("core_desire", ""),
                    "fear": c.get("core_fear", ""),
                    "flaw": c.get("flaw", ""),
                    "traits": c.get("traits", []),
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
        plan_data = payload.plan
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
            {"pid": project_id, "snapshot": json_dumps(plan_data)},
        )
        plan_ver_id = str(plan_ver.mappings().one()["id"])

        await session.execute(
            text("UPDATE projects SET current_plan_version_id = :pvid WHERE id = :pid"),
            {"pvid": plan_ver_id, "pid": project_id},
        )

        # 5. Goals: book -> volume -> per-chapter.
        # The demo fixture has all three levels; onboarding used to create only a
        # volume goal, which left `chapters.goal_id` NULL and made structural
        # completion (and therefore `goal_reached`) unreachable forever.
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
                "description": plan_data.get("volume_goal", ""),
                "payoff": plan_data.get("volume_goal", ""),
                "plan": plan_ver_id,
            },
        )
        book_goal_id = str(book_goal.mappings().one()["id"])

        vol_goal = await session.execute(
            text(
                """
                INSERT INTO goals
                    (project_id, parent_id, level, ref_no, title, status, progress,
                     structural_completion, promised_payoff, hook_type, plan_version_id)
                VALUES
                    (:pid, :parent, 'volume', 1, :title, 'active', 0.05, 0.05,
                     :payoff, 'milestone', :plan)
                RETURNING id
                """
            ),
            {
                "pid": project_id,
                "parent": book_goal_id,
                "title": plan_data.get("volume_title", "第一卷：起势"),
                "payoff": plan_data.get("volume_goal", "击败前期阻碍，完成立足"),
                "plan": plan_ver_id,
            },
        )
        vol_goal_id = str(vol_goal.mappings().one()["id"])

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

        # 9. Baseline state snapshot (v0)
        state = await load_state(session, project_id)
        await session.execute(
            text(
                """
                INSERT INTO state_snapshots
                    (project_id, chapter_id, state_version, branch_no,
                     snapshot_schema_version, checksum, snapshot, kind, plan_version_id)
                VALUES
                    (:pid, NULL, 0, 1, 1, :cs, CAST(:data AS JSONB), 'baseline', :pvid)
                """
            ),
            {
                "pid": project_id,
                "cs": checksum(state),
                "data": json_dumps(state),
                "pvid": plan_ver_id,
            },
        )


    return {
        "project_id": project_id,
        "title": payload.title,
        "first_chapter_id": first_chapter_id,
        "status": "ready",
    }
