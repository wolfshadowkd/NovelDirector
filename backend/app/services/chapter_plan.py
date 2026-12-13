"""重新生成章节规划（单元剧情弧 + 局面卡）。

## 为什么需要这个入口

局面卡只在"这一章要开写的那一刻"排一次（`next_chapter.ensure_next_chapter`）。
排完就固定了：作者觉得这一章的靶心不对、要素太挤、钩子不好，除了删章重来没有别的路。
删除会连带作废回合账本与已写的正文，代价远大于"重排一张卡"。

所以补一条显式的重排路径。它**不是**"重新生成整本书"，只动这一章的局面卡：
换一个新计划版本（旧版本留着可回滚），并把执行上下文缓存清掉，让导演台重新读。

## 顺序：先补 Bible，再排卡

排卡吃的是 Bible 的档案（在场角色、地点、道具）。档案没扩写时，蓝图只能对着一片
空白编——编出来的要素和人物在正文里对不上，而这正是"重排一次还是漂"的根因。

所以点按钮时先判一次：这一章**涉及的模块**（人物 / 地点 / 道具 / 关系）在
`bibles.module_status` 里是否都到了 `expanded` / `not_applicable`。没到就先跑对应的
扩写波次（`bible_pipeline.expand_bible`），补完再排卡。

扩写失败**不阻断**重排：作者要的是"这一章重新规划"，Bible 没补上是质量问题，
不该让他连按钮都点不动。失败原因随响应带回去，界面上明说。

## 什么时候不许重排

已经写过正文的章不许重排：局面卡换了，正文还是按旧卡写的，两边对不上，而作者
多半没意识到这一点。定稿的更不行。判定用三个硬事实——有 `chapter_versions`、
有字数、状态已定稿——任一成立就拒绝，并把原因说清楚（"先回滚正文"）。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one
from app.services import bible_store
from app.services.bible_pipeline import WAVE_MODULES, build_context, expand_bible

logger = logging.getLogger("noveldirector.chapter_plan")

__all__ = [
    "MODULE_WAVE",
    "WAVE_LABELS",
    "involved_modules",
    "needed_waves",
    "regenerate_chapter_plan",
]

#: 模块 → 它所在的扩写波次。扩写是**按波**跑的，不能只补一个模块。
MODULE_WAVE: dict[str, str] = {
    module: wave for wave, modules in WAVE_MODULES.items() for module in modules
}

#: 界面用的短标签。裸的 `wave2a` 是内部波次号，作者看不出这次到底补了什么。
WAVE_LABELS: dict[str, str] = {
    "wave1": "世界规则与能力体系",
    "wave2a": "人物与关系",
    "wave2b": "势力 / 地点 / 道具",
    "wave2c": "谜题与信息边界",
}

#: 波次执行顺序。wave1 是前提（世界规则），2A/2B/2C 之间没有依赖但保持稳定顺序，
#: 便于日志对照与复现。
_WAVE_ORDER: tuple[str, ...] = ("wave1", "wave2a", "wave2b", "wave2c")

#: 这些状态表示"这个模块的细节已经补过"（`not_applicable` = 本书不需要这一模块）。
_EXPANDED = frozenset({"expanded", "not_applicable"})

#: 已经写过正文的章节状态：重排会让正文与局面卡对不上。
_LOCKED_STATUSES = frozenset({"finalized", "published"})


async def involved_modules(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    user_id: str | None = None,
) -> set[str]:
    """这一章的局面卡会用到 Bible 的哪几个模块。

    复用 `cast_prep` 的选人逻辑：它在排卡之前算的就是"这一章要上台的实体"，
    口径必须一致——否则会出现"预补时按 A 清单补，扩写时按 B 清单扩"。

    两个角色以上就带上 `relationships`：本章有对手戏，关系档案是冲突的基础，
    缺了它蓝图只能写"两人有矛盾"这种没有抓手的话。
    """
    from app.services import chapter_execution, cast_prep

    try:
        runtime, document, _contract, _arch = await chapter_execution._load_or_init_runtime_state(
            session, project_id, user_id=user_id, chapter_no=chapter_no
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("chapter_plan: 读运行时状态失败，按全模块判扩写：%s", exc)
        return set(MODULE_WAVE)

    state = (
        runtime.model_dump(mode="json") if hasattr(runtime, "model_dump") else runtime
    )
    cast = cast_prep.cast_for_chapter(document, state)
    modules = {item["module"] for item in cast if item.get("module") in MODULE_WAVE}
    if sum(1 for item in cast if item["module"] == "characters") >= 2:
        modules.add("relationships")
    modules |= _supporting_modules(document, cast)
    return modules or {"characters", "locations"}


#: 别人"顺带被用上"的模块 —— 它们没有自己的入场判断，只要有人在舞台上就得能查。
#:
#: 局面卡与提示词都吃这些字段，但 `cast_for_chapter` 只认角色 / 地点 / 道具：
#:
#: * `worlds`（环境、聚落、空间结构）与 `rules`（生效条件与后果）：蓝图写
#:   "要素受什么规则约束"、压力包写场景时都要用；骨架期它们只到 `blueprint`。
#: * 已登台势力（`stage=active`）：没有势力档案，压力包的对手就只能是一个人的
#:   名字，"谁在拦、他们怎么招呼、底线在哪"全空。inactive 势力是后期储备，
#:   不当场扩写——它还没上台，提前写死反而限制后面的走向。
_SUPPORTING_MODULES = frozenset({"worlds", "rules"})

#: 全书级表字段在判断里的"模块名"。它不是 Bible 实体模块，不参与 `MODULE_WAVE` 查表，
#: 只在 `needed_waves` 里单独判内容。
_COMMON_KNOWLEDGE_MODULE = "common_knowledge_baseline"
#: 表字段的"已补"状态。由 `_ensure_bible_expanded` 在扩写成功后写回 `module_status`，
#: 让下一次开章不必为一个已经写好的字段再跑一遍 wave2c。
_EXPANDED_KNOWLEDGE = "expanded"


def _supporting_modules(document: Any, cast: list[dict[str, Any]]) -> set[str]:
    """角色 / 地点 / 道具以外，这一章还会用到、但没被 `cast_for_chapter` 收进来的模块。"""
    from app.services.bible_dispatch import is_active

    if not isinstance(document, dict):
        return set()
    modules: set[str] = set(_SUPPORTING_MODULES)
    active_factions = [
        f for f in (document.get("factions") or []) if isinstance(f, dict) and is_active(f)
    ]
    if active_factions or any(item.get("module") == "characters" for item in cast):
        # 角色上场但势力全空，同样要补：对手属于哪个势力是蓝图的硬输入
        # （`bible_gate` 对开篇的要求就是"至少一个具名对手所属势力"）。
        modules.add("factions")
    if not document.get("common_knowledge_baseline"):
        # 常识基线挂在 wave2c 上，但它是**全书级**表字段，不是谜题实体。
        # 多数书的谜题模块停在 pending / 不适用，于是开章前这一项从来没被补过——
        # 蓝图与写手只能把"这个世界的人默认知道什么"现编。
        modules.add("common_knowledge_baseline")
    return modules


#: 不再由开章流程自动扩写的模块。
#:
#: 理由不是"这些模块不重要"，而是**扩写的时机错了**：
#:
#: * 它们的演出字段（`appearance` / `voice_profile` / `sensory_detail` /
#:   `physical_appearance`）与 `cast_prep.PERFORMANCE_CORE_FIELDS` **完全重合**，
#:   而 `cast_prep` 是按"这一章谁上场"补的——扩写补的是"核心档位全员 + 周边
#:   所有地点道具"，同一件事做两遍，一遍按需一遍盲目。
#: * 深层履历（`background` / `personality` / `structure` / `doctrine`）按设计
#:   就是"触发到再补"，提前写死只会限制后续交互。
#: * 新实体的创建已经在 `WAVE_CREATION_BLOCKS` 里停掉了，这里再跑一波只会
#:   重写一遍已有实体的细节，然后把 `module_status` 从 blueprint 推到 expanded，
#:   让界面看起来"补过了"，实际什么也没变。
#:
#: 它们的细节由 `cast_prep` 按蓝图点名的名单补；真需要新实体时走
#: `emergent_named_entities` 定稿回流。
_ON_DEMAND_MODULES: frozenset[str] = frozenset(
    {"characters", "relationships", "factions", "locations", "items", "mysteries"}
)


def needed_waves(module_status: dict[str, str], modules: set[str]) -> list[str]:
    """开章前还要跑哪几波扩写。

    只剩两件事：

    * **wave1**（世界 / 规则 / 力量体系）——蓝图写 `cost_principles`、要素的
      `trigger`、压力包的对手手段时都要吃规则的具体边界，必须在排卡前补。
    * **wave2c 的常识基线**——它挂在 wave2c 上，是全书级表字段，不能永远空着。
      注意这里只认 `common_knowledge_baseline` 这个键：谜题实体本身属于
      `_ON_DEMAND_MODULES`，不会再拉一波 wave2c。

    其余模块（`_ON_DEMAND_MODULES`）一律不参与判定。这条判断是**结构性**的，
    不靠 `module_status` 里写 `not_applicable`——把它们标成"不适用"会让圣经页
    显示成"本书不需要人物/地点"，而它们明明是有的、也补过细节。
    """
    waves: set[str] = set()
    if (
        _COMMON_KNOWLEDGE_MODULE in modules
        and module_status.get(_COMMON_KNOWLEDGE_MODULE) != _EXPANDED_KNOWLEDGE
    ):
        waves.add(MODULE_WAVE["mysteries"])
    for module in modules:
        if module == _COMMON_KNOWLEDGE_MODULE or module in _ON_DEMAND_MODULES:
            continue
        if str(module_status.get(module) or "pending") in _EXPANDED:
            continue
        wave = MODULE_WAVE.get(module)
        if wave:
            waves.add(wave)
    return [wave for wave in _WAVE_ORDER if wave in waves]


async def _ensure_bible_expanded(
    session: AsyncSession,
    project_id: str,
    *,
    modules: set[str],
    user_id: str | None,
) -> dict[str, Any]:
    """跑掉缺的扩写波次。返回 `{waves, error, module_status, problems}`。"""
    bible = await bible_store.current_bible(session, project_id)
    if bible is None:
        return {
            "waves": [],
            "error": "这本书还没有故事圣经，无法判断扩写状态",
            "module_status": {},
            "problems": [],
        }

    status = dict(bible.module_status)
    waves = needed_waves(status, modules)
    if not waves:
        return {"waves": [], "error": "", "module_status": status, "problems": []}

    logger.info(
        "chapter_plan: 开章前补扩写 %s（本章涉及模块 %s；角色/地点/道具的演出细节"
        "改由 cast_prep 按蓝图点名补）",
        waves,
        sorted(modules),
    )
    try:
        ctx = await build_context(session, project_id)
        aggregate, result = await expand_bible(
            session, project_id, ctx, waves=waves, user_id=user_id
        )
    except Exception as exc:  # noqa: BLE001
        # 扩写失败不挡重排：作者要的是"重新规划这一章"，Bible 没补上是质量问题，
        # 不该让他连按钮都点不动。原因随响应带回去，界面上明说。
        logger.warning("chapter_plan: Bible 扩写失败（继续排卡）：%s", exc)
        return {
            "waves": waves,
            "error": str(getattr(exc, "message", "") or exc),
            "module_status": status,
            "problems": [],
        }
    return {
        "waves": waves,
        "error": "",
        "module_status": await _settle_knowledge_status(
            session, aggregate, requested=_COMMON_KNOWLEDGE_MODULE in modules
        ),
        "problems": list(result.get("problems") or []),
    }


async def _settle_knowledge_status(
    session: AsyncSession | None, aggregate: Any, *, requested: bool
) -> dict[str, str]:
    """把「常识基线到底补了没有」写回 `module_status`。

    wave2c 的 `module_status` 记的是**谜题实体**的状态，与表字段无关：一份没有谜题
    线的书，wave2c 跑完以后 `mysteries` 仍是 `blueprint`（或 `not_applicable`），
    常识基线却可能已经写好了。所以单独记一个键，按表字段的实际内容判——
    否则每次开章都会为一个已经写好的字段再跑一遍 wave2c。
    """
    status = dict(getattr(aggregate, "module_status", {}) or {})
    if requested:
        status[_COMMON_KNOWLEDGE_MODULE] = (
            _EXPANDED_KNOWLEDGE
            if getattr(aggregate, "common_knowledge_baseline", None)
            else status.get(_COMMON_KNOWLEDGE_MODULE, "pending")
        )
        try:
            await bible_store.set_module_status(
                session, aggregate.id, {_COMMON_KNOWLEDGE_MODULE: status[_COMMON_KNOWLEDGE_MODULE]}  # type: ignore[arg-type]
            )
        except Exception as exc:  # noqa: BLE001 - 记状态失败不该拖垮排卡
            logger.warning("chapter_plan: 常识基线状态写回失败：%s", exc)
    return status


async def _blocked_reason(
    session: AsyncSession, project_id: str, chapter_id: str
) -> tuple[str, dict[str, Any] | None]:
    """能不能重排。返回 `(原因, 章节行)`；原因为空表示可以。"""
    row = await fetch_one(
        session,
        "SELECT id, chapter_no, title, status, word_count FROM chapters "
        "WHERE id = :cid AND project_id = :pid",
        cid=chapter_id,
        pid=project_id,
    )
    if row is None:
        return "章节不存在", None

    status = str(row.get("status") or "")
    if status in _LOCKED_STATUSES:
        return f"本章已{'发布' if status == 'published' else '定稿'}，重排会让正文与局面卡对不上", row

    written = await fetch_one(
        session,
        "SELECT COUNT(*) AS n FROM chapter_versions WHERE chapter_id = :cid",
        cid=chapter_id,
    )
    if int((written or {}).get("n") or 0) > 0:
        return "本章已经渲染过正文，重排会让正文与局面卡对不上（先回滚正文再重排）", row
    if int(row.get("word_count") or 0) > 0:
        return "本章已有正文（字数非零），重排会让正文与局面卡对不上", row
    return "", row


async def regenerate_chapter_plan(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """重排这一章的局面卡。返回一份可展示的报告。

    报告字段：`ok` / `chapter_no` / `title` / `bible_waves`（先补了哪几波）/
    `bible_error`（扩写失败原因，非空时界面要显示）/ `error`（重排失败原因）/
    `warnings`（蓝图自带的降级说明）。
    """
    from app.services import chapter_execution
    from app.services.next_chapter import regenerate_chapter_card

    reason, row = await _blocked_reason(session, project_id, chapter_id)
    if reason:
        return {
            "ok": False,
            "chapter_no": (row or {}).get("chapter_no"),
            "title": "",
            "bible_waves": [],
            "bible_wave_labels": [],
            "bible_error": "",
            "error": reason,
            "warnings": [],
        }
    chapter_no = int((row or {}).get("chapter_no") or 0)

    modules = await involved_modules(
        session, project_id, chapter_no=chapter_no, user_id=user_id
    )
    bible_report = await _ensure_bible_expanded(
        session, project_id, modules=modules, user_id=user_id
    )

    result = await regenerate_chapter_card(
        session, project_id, chapter_id, chapter_no=chapter_no, user_id=user_id
    )

    # 缓存里的旧局面卡必须扔掉：不扔的话导演台还按旧卡推演，
    # 作者点了重排却看不出任何变化，只会再点一次。
    chapter_execution._EXECUTION_STATE_CACHE.pop(f"{project_id}:{chapter_id}", None)

    payload = result.get("payload") or {}
    return {
        "ok": bool(result.get("ok")),
        "chapter_no": chapter_no,
        "title": str(payload.get("title") or ""),
        "bible_waves": bible_report["waves"],
        # 界面读这个，别读 `bible_waves`：波次号是内部编号，作者看不懂补了什么。
        "bible_wave_labels": [
            WAVE_LABELS.get(wave, wave) for wave in bible_report["waves"]
        ],
        "bible_error": bible_report["error"],
        "error": str(result.get("error") or ""),
        "warnings": list(payload.get("warnings") or []),
    }
