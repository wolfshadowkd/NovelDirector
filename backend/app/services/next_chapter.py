"""章节局面卡：按**实际发生的事**现场排，不预排、不写死。

## 为什么不在建书时排

建书期预排三章，等于让第 2、3 章对着「以为会发生」的剧情写：CH01 的局面卡说
「钻出石缝」，CH02 的要素却按「被压在楼板下」设计——作者在第 1 章怎么选都不算数。
局面卡只在**真正要开写的那一刻**排，吃的是当时的真实状态：第一章吃 Genesis 的
t=0，第二章吃第一章结算后的 Canon（人在哪、丢了什么、谁看见了什么）。
第一章和后面每一章走同一条路径，没有特例。

## 两个入口

* `ensure_next_chapter()`：书里还没有下一条要写的章时，排一章并把行写进库。
  典型时机：建书之后第一次进导演台；上一章结算提交之后。
* `blueprint_for_chapter()`：章节已经存在（比如卷结构排过骨架），但快照里没有
  它的局面卡时，只补这张卡并写回快照，不新建章节。

## 一条原则：只追加，不改历史

新章写进新的 `plan_versions` 版本（`is_current` 指向它），`chapters` / `goals`
只插一行，不碰任何已有章节。原因是这些行被 `chapter_versions` /
`state_snapshots` / `delta_items` 引用着——改历史行的章号或标题，回滚链就对不上了。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.db.session import fetch_one
from app.schemas.arc_blueprint import ChapterBlueprint
from app.services import craft, length
from app.services.common import json_dumps

logger = logging.getLogger("noveldirector.next_chapter")

__all__ = ["blueprint_for_chapter", "ensure_next_chapter", "regenerate_chapter_card"]


def _slug_title(raw: Any) -> str:
    text_value = str(raw or "").strip()
    return text_value or "未命名章节"


async def _next_open_chapter(session: AsyncSession, project_id: str) -> dict[str, Any] | None:
    """第一个还没开始写的章（`outlined`，且没有正文版本）。"""
    return await fetch_one(
        session,
        """
        SELECT c.id, c.chapter_no, c.status, c.title
          FROM chapters c
         WHERE c.project_id = :pid
           AND c.status = 'outlined'
         ORDER BY c.chapter_no
         LIMIT 1
        """,
        pid=project_id,
    )


async def _counts(session: AsyncSession, project_id: str) -> tuple[int, int]:
    row = await fetch_one(
        session,
        """
        SELECT COUNT(*) AS total,
               COUNT(*) FILTER (
                   WHERE status IN ('finalized', 'published')
               ) AS done
          FROM chapters
         WHERE project_id = :pid
        """,
        pid=project_id,
    ) or {}
    return int(row.get("total") or 0), int(row.get("done") or 0)


async def _generate_card(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    user_id: str | None,
) -> tuple[ChapterBlueprint, str] | dict[str, Any]:
    """排一张局面卡。成功返回 `(bp, arc_summary)`，失败返回带 `error` 的字典。"""
    from app.services import volume_state as volume_state_service
    from app.services import bible_store
    from app.services.arc_blueprint import generate_arc_blueprint_v3
    from app.services.cast_prep import ensure_cast_ready, only_ids_of
    from app.services.chapter_execution import _load_or_init_runtime_state
    from app.services.director_v3 import resolve_active_arc
    from app.services.story_pressure import load_or_create_canon

    project = await fetch_one(
        session,
        """
        SELECT p.id, p.title, p.genre_primary, p.platform_id,
               p.narrative_architecture, p.current_plan_version_id,
               p.chapter_word_target
          FROM projects p
         WHERE p.id = :pid
        """,
        pid=project_id,
    )
    if not project:
        return {"created": False, "chapter_id": None, "chapter_no": None, "source": "missing"}

    architecture = project.get("narrative_architecture") or {}
    # 幕不带章号：只能按 `current=true` 找。找不到（旧项目架构已清空）才退回 arc_01。
    active_arc = resolve_active_arc(architecture, 0)
    if active_arc and active_arc.get("resolved_at_chapter"):
        # 上一幕已经走完但指针没抬上来（旧项目、或定稿时的推进失败）：
        # 在这里补一次。否则新章会继续按一幕已经结束的局面卡来排。
        active_arc = await volume_state_service.advance_arc(
            session, project_id, chapter_no=chapter_no
        ) or active_arc
        refreshed = await fetch_one(
            session,
            "SELECT narrative_architecture FROM projects WHERE id = :pid",
            pid=project_id,
        )
        architecture = (refreshed or {}).get("narrative_architecture") or architecture
    target_arc_id = str((active_arc or {}).get("arc_id") or "arc_01")

    # 当前真实状态才是这一章的局面起点。第一章吃 Genesis 的 t=0，
    # 后面每一章吃上一章结算后的 Canon。
    runtime_state, bible_doc, contract_doc, _arch = await _load_or_init_runtime_state(
        session, project_id, user_id=user_id, chapter_no=chapter_no
    )
    starting_state = (
        runtime_state.model_dump(mode="json")
        if hasattr(runtime_state, "model_dump")
        else runtime_state
    )

    # 演出卡不在这里补。
    #
    # 这里补不了：`build_context()` 里没有章节信息，此刻还不知道这一章要谁上台，
    # 只能按"核心档位全员 + 此刻在场 + 开局地点 + 背包道具"这个超集猜。实测一个
    # 三章的书，排卡前补出来的人有一半这一章根本没戏——白烧一次调用，还把
    # `module_status` 推成"已补"，让界面以为细节都齐了。
    #
    # 名单在蓝图里（`involved_*_ids`），所以补在排卡之后、返回之前，见函数尾部。

    # 模块级扩写：世界与规则 + 开局常识基线。
    #
    # 演出卡补的是"这个人长什么样"，这一层补的是"这一章受什么规则约束、
    # 读者默认知道什么"。它们在骨架期只到 `blueprint`，而开章前从来没有人跑过
    # wave1——蓝图于是只能对着一片空白编：规则的具体边界、时钟落在哪个条件上、
    # 哪些常识人人都知道，全靠模型即兴。
    #
    # 与重排路径（`chapter_plan.regenerate_chapter_plan`）同一把尺子：
    # 判据、波次、失败行为都在那里，这里只负责在开新章时也跑一遍。
    #
    # 2026-12-13 起只剩 wave1（世界/规则）与常识基线：人物、关系、势力、地点、
    # 道具的演出细节改由函数尾部按蓝图名单补，扩写不再造实体，
    # 见 `bible_pipeline.WAVE_CREATION_BLOCKS`。
    try:
        from app.services import chapter_plan

        modules = await chapter_plan.involved_modules(
            session, project_id, chapter_no=chapter_no, user_id=user_id
        )
        report = await chapter_plan._ensure_bible_expanded(
            session, project_id, modules=modules, user_id=user_id
        )
        if report.get("waves"):
            logger.info(
                "next_chapter: 第 %s 章开章前补了 %s%s",
                chapter_no,
                report["waves"],
                f"（失败：{report['error']}）" if report.get("error") else "",
            )
        if report.get("waves") and not report.get("error"):
            bible_doc = await bible_store.load_document(session, project_id) or bible_doc
    except Exception as exc:  # noqa: BLE001
        logger.warning("next_chapter: 第 %s 章模块扩写失败，按原档案排卡：%s", chapter_no, exc)

    # L0 压力法则必须进提示词，否则模型只能凭空发明 id。
    #
    # 这里曾经漏传 `pressure_canon`，后果不是"少一块展示"，而是整条 L1 链路静默
    # 失效：`build_l1_instruction`（对手名册 / 代价表 / 倒计时池）从未拼进提示词，
    # `_attach_chapter_pressure`（收敛 + 校验 + 从 canon 补齐）从未运行。模型于是
    # 照着 schema 里那句「引用 PressureCanon.cost_table[].cost_id」自己编了一批
    # 长得很像的 slug——`char_mengliu`（圣经里的角色）、
    # `cost_dangji_peie_koujian`（canon 里根本没有这条）——界面只能显示原始 id，
    # Director 也只能把 slug 当成"代价"往正文里抄。
    #
    # canon 已经存在时这一步是纯读（一次 SELECT）；只有真没有才生成一次。
    # 读失败不能拖垮排章：canon 是"这章更有戏"的加成，不是"这章能不能写"的前提，
    # 拿不到就当这本书没有 L0 法则，蓝图退回 v3.0 行为。
    pressure_canon = None
    try:
        pressure_canon = await load_or_create_canon(
            session,
            project_id=project_id,
            kernel={},
            bible=bible_doc or {},
            contract=contract_doc or {},
            genre_primary=str(project.get("genre_primary") or ""),
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("next_chapter: L0 压力法则读取失败，本章不带压力包：%s", exc)

    try:
        blueprint = await generate_arc_blueprint_v3(
            session=session,
            kernel={},
            bible=bible_doc or {},
            genesis=starting_state,
            contract=contract_doc or {},
            architecture=architecture,
            starting_state=starting_state,
            target_arc_id=target_arc_id,
            chapter_word_target=int(project.get("chapter_word_target") or 2500),
            platform_id=project.get("platform_id"),
            only_current=True,
            pressure_canon=pressure_canon,
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001 - 排不出来不该把当前操作拖垮
        logger.warning("next_chapter: 第 %s 章局面卡生成失败：%s", chapter_no, exc)
        return {
            "created": False,
            "chapter_id": None,
            "chapter_no": None,
            "source": "generation_failed",
            "error": str(getattr(exc, "message", "") or exc),
        }

    if not blueprint.chapters:
        return {
            "created": False,
            "chapter_id": None,
            "chapter_no": None,
            "source": "generation_failed",
            "error": "蓝图生成器没有给出任何章节",
        }
    chapter = blueprint.chapters[0]

    # 排完卡才知道这一章真正要谁上台，所以演出卡补在这里。
    #
    # 蓝图点名了 `involved_character_ids` / `_location_ids` / `_item_ids`——这就是
    # "这一章要补哪些 Bible 细节"的完整答案。只补这几个：补得多是浪费调用，还把
    # 界面的"已补"状态提前推满；补得少，写手写正文时照样现编外貌与口吻。
    #
    # 名单为空（旧快照、或模型没点名）时 `cast_for_chapter` 退回超集模式，不会
    # 一章都不补。失败不挡开写：演出卡是加成，不是前提。
    try:
        prep = await ensure_cast_ready(
            session,
            project_id,
            document=bible_doc or {},
            starting_state=starting_state,
            chapter_no=chapter_no,
            user_id=user_id,
            only_ids=only_ids_of(chapter),
        )
        if prep.get("written"):
            logger.info(
                "next_chapter: 第 %s 章按蓝图名单补了 %s 个演出卡（%s）",
                chapter_no,
                prep["written"],
                "、".join(f["entity_id"] for f in prep.get("filled") or []),
            )
        elif prep.get("error"):
            logger.warning("next_chapter: 第 %s 章演出卡补全未生效：%s", chapter_no, prep["error"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("next_chapter: 第 %s 章演出卡补全失败，正文将按原档案写：%s", chapter_no, exc)

    return chapter, blueprint.arc_summary


async def _snapshot_with_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_payload: dict[str, Any],
    *,
    arc_summary: str,
    volume: dict[str, Any] | None,
    new_version: bool,
) -> None:
    """把这张局面卡写进当前 `plan_versions` 快照。

    `new_version=False`：章节早就存在（卷结构排过骨架），这里只补它的局面卡，
    就地改当前快照 —— 不新开版本，因为「补一张缺的卡」不是一次设计变更。
    `new_version=True`：新章需要自己的设计版本：换 `is_current` 到新版本，
    旧版本原样保留，回滚时能回答「第 N 章当初是按什么排的」。
    """
    current_plan = await fetch_one(
        session,
        "SELECT id, plan_snapshot FROM plan_versions "
        "WHERE project_id = :pid AND is_current = TRUE "
        "ORDER BY version DESC LIMIT 1",
        pid=project_id,
    )
    previous: dict[str, Any] = {}
    if current_plan and isinstance(current_plan.get("plan_snapshot"), dict):
        previous = dict(current_plan["plan_snapshot"])

    chapters = [
        ch
        for ch in (previous.get("chapters") or [])
        if isinstance(ch, dict) and ch.get("chapter_no") != chapter_payload.get("chapter_no")
    ]
    chapters.append(chapter_payload)
    previous["chapters"] = sorted(chapters, key=lambda ch: int(ch.get("chapter_no") or 0))
    previous["volume_title"] = (volume or {}).get("title") or previous.get("volume_title")
    previous["volume_goal"] = previous.get("volume_goal") or arc_summary

    if not new_version and current_plan:
        await session.execute(
            text("UPDATE plan_versions SET plan_snapshot = CAST(:snapshot AS JSONB) WHERE id = :id"),
            {"snapshot": json_dumps(previous), "id": current_plan["id"]},
        )
        return

    await session.execute(
        text(
            """
            INSERT INTO plan_versions
                (project_id, version, kind, plan_snapshot, note, is_current)
            VALUES (
                :pid,
                COALESCE((SELECT MAX(version) FROM plan_versions WHERE project_id = :pid), 0) + 1,
                'chapter_card', CAST(:snapshot AS JSONB), :note, FALSE
            )
            """
        ),
        {
            "pid": project_id,
            "snapshot": json_dumps(previous),
            "note": f"第 {chapter_payload.get('chapter_no')} 章局面卡",
        },
    )
    await session.execute(
        text("UPDATE plan_versions SET is_current = FALSE WHERE project_id = :pid"),
        {"pid": project_id},
    )
    await session.execute(
        text(
            "UPDATE plan_versions SET is_current = TRUE WHERE project_id = :pid "
            "AND version = (SELECT MAX(version) FROM plan_versions WHERE project_id = :pid)"
        ),
        {"pid": project_id},
    )
    await session.execute(
        text("UPDATE projects SET current_plan_version_id = "
             "(SELECT id FROM plan_versions WHERE project_id = :pid AND is_current), "
             "updated_at = now() WHERE id = :pid"),
        {"pid": project_id},
    )


async def blueprint_for_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    chapter_no: int,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """章节已存在但快照里没有它的局面卡：现场排一张并写回，返回它的数据。

    为什么必须有这条：快照里读不到时，导演台会退化成一份写死的通用蓝图——
    于是「第一章炸裂，第二章开始每章都是探查线索→遭遇周旋→底牌突围」，
    而作者看不出哪里错了。宁可多花一次模型调用，也不要静默换模板。
    失败直接抛 `HardValidationFailed`：调用方不该用一份通用骨架替作者顶上。
    """
    result = await _generate_card(session, project_id, chapter_no=chapter_no, user_id=user_id)
    if isinstance(result, dict):
        # 不返回 None 让调用方去套通用骨架：把模型的真实失败原因带出去。
        raise HardValidationFailed(
            f"第 {chapter_no} 章的局面卡没有排出来："
            f"{result.get('error') or '模型没有返回可用结果'}，请重试"
        )
    bp, arc_summary = result

    volume = await fetch_one(
        session,
        "SELECT g.id, g.title FROM goals g JOIN chapters c ON c.goal_id = g.id "
        "WHERE c.id = :cid",
        cid=chapter_id,
    )
    payload = bp.model_dump(mode="json")
    payload.update({"chapter_no": int(chapter_no), "title": _slug_title(bp.working_title)})
    await _snapshot_with_chapter(
        session,
        project_id,
        payload,
        arc_summary=arc_summary,
        volume=volume,
        new_version=False,
    )
    try:
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("next_chapter: 第 %s 章局面卡写回快照失败（本次仍按它推演）：%s", chapter_no, exc)
    return payload


async def regenerate_chapter_card(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    chapter_no: int,
    user_id: str | None = None,
) -> dict[str, Any]:
    """按当前真实状态**重排**这一章的局面卡，并写进一个新的计划版本。

    与 `blueprint_for_chapter` 的区别：那个是"快照里没有卡，补一张"（就地改当前
    快照）；这里是"作者对现有局面卡不满意，重排一张"——必须**新开一个版本**，
    旧版本原样保留，否则作者回滚时看不到"当初那张卡长什么样"。

    返回 `{ok, payload, arc_summary, error}`：失败把原因带出来，不抛。
    写库失败不回滚内存里的结果（本次会话仍按新卡推演），但要告警。
    """
    result = await _generate_card(session, project_id, chapter_no=chapter_no, user_id=user_id)
    if isinstance(result, dict):
        return {
            "ok": False,
            "payload": None,
            "arc_summary": "",
            "error": str(result.get("error") or "局面卡生成失败"),
        }
    bp, arc_summary = result

    volume = await fetch_one(
        session,
        "SELECT g.id, g.title FROM goals g JOIN chapters c ON c.goal_id = g.id "
        "WHERE c.id = :cid",
        cid=chapter_id,
    )
    payload = bp.model_dump(mode="json")
    payload.update({"chapter_no": int(chapter_no), "title": _slug_title(bp.working_title)})
    await _snapshot_with_chapter(
        session,
        project_id,
        payload,
        arc_summary=arc_summary,
        volume=volume,
        new_version=True,
    )
    # 章节标题跟着新卡走：否则侧栏还挂着旧标题，作者会以为重排没生效。
    await session.execute(
        text("UPDATE chapters SET title = :title, updated_at = now() WHERE id = :cid"),
        {"title": payload["title"], "cid": chapter_id},
    )
    try:
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning(
            "next_chapter: 第 %s 章局面卡重排后写库失败（本次仍按新卡推演）：%s", chapter_no, exc
        )
        return {
            "ok": True,
            "payload": payload,
            "arc_summary": arc_summary,
            "error": f"写库失败，仅本次会话生效：{exc}",
        }
    return {"ok": True, "payload": payload, "arc_summary": arc_summary, "error": ""}


async def ensure_next_chapter(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    allow_growth: bool = True,
) -> dict[str, Any]:
    """保证「下一条要写的章」存在，返回 `{created, chapter_id, chapter_no, source}`。

    调用时机：导演台打开时、以及上一章结算提交之后。

    分支：
    * 有 `outlined` 的章 → 直接用它（卷结构排过骨架，局面卡稍后按需补）；
    * 一章都没有 → 现场排**第一章**的局面卡并建章（新建书第一次进导演台）；
    * 有章但都没定稿 → 「下一章」就是当前这一章，不往前排；
    * 否则现场排下一章的局面卡并建章。
    生成失败**不阻断**——返回带 `error` 的结果，调用方决定怎么告诉作者。
    """
    existing = await _next_open_chapter(session, project_id)
    if existing:
        return {
            "created": False,
            "chapter_id": str(existing["id"]),
            "chapter_no": int(existing["chapter_no"]),
            "source": "planned",
        }

    if not allow_growth:
        return {"created": False, "chapter_id": None, "chapter_no": None, "source": "none"}

    total, done = await _counts(session, project_id)
    if total > 0 and done < total:
        # 还有没定稿的章：不新排——「下一章」就是当前这一章
        return {"created": False, "chapter_id": None, "chapter_no": None, "source": "in_flight"}

    next_no = int(total) + 1
    result = await _generate_card(session, project_id, chapter_no=next_no, user_id=user_id)
    if isinstance(result, dict):
        return result
    bp, arc_summary = result

    from app.services import volume_state as volume_state_service

    # 章号一律由位置决定：蓝图里的 `chapter_no` 是幕内的章序，不是全书章号。
    chapter_title = _slug_title(bp.working_title)

    preset_row = await fetch_one(
        session,
        "SELECT length_preset FROM chapters WHERE project_id = :pid "
        "ORDER BY chapter_no DESC LIMIT 1",
        pid=project_id,
    )
    preset = length.normalize_preset((preset_row or {}).get("length_preset") or length.DEFAULT_PRESET)

    # 挂卷：**当前活跃卷**，不是 ref_no 最小的那一卷。
    #
    # 旧实现写死 `ORDER BY ref_no LIMIT 1`，于是全书所有章都挂在第一卷上，
    # 第二卷以后的目标行永远 0 章，`plan_next_volume` 也因此永远判「上一卷
    # 没写完」。卷的推进由 `volume_state` 在封卷时完成，这里只读当前指针。
    volume = await volume_state_service.ensure_active_volume(
        session, project_id, chapter_no=next_no
    )

    plan_row = await fetch_one(
        session,
        "SELECT id FROM plan_versions WHERE project_id = :pid AND is_current = TRUE "
        "ORDER BY version DESC LIMIT 1",
        pid=project_id,
    )
    plan_id = (plan_row or {}).get("id")

    pov = await fetch_one(
        session,
        "SELECT id FROM characters WHERE project_id = :pid "
        "AND role IN ('protagonist', 'deuteragonist') "
        "ORDER BY CASE role WHEN 'protagonist' THEN 0 ELSE 1 END, created_at LIMIT 1",
        pid=project_id,
    )

    payload = bp.model_dump(mode="json")
    payload.update({"chapter_no": next_no, "title": chapter_title})
    hook_type = craft.infer_hook_type({**payload, "chapter_no": next_no})

    goal = await fetch_one(
        session,
        """
        INSERT INTO goals
            (project_id, parent_id, level, ref_no, title, description,
             must_happen, promised_payoff, hook_type, structural_completion,
             status, plan_version_id)
        VALUES
            (:pid, :parent, 'chapter', :no, :title, :description,
             CAST(:must AS JSONB), :payoff, :hook, 0, 'active', :plan)
        RETURNING id
        """,
        pid=project_id,
        parent=(volume or {}).get("id"),
        no=next_no,
        title=chapter_title,
        description=bp.chapter_goal,
        must=json_dumps([bp.chapter_goal]),
        payoff=bp.hook_requirement,
        hook=hook_type,
        plan=plan_id,
    )

    chapter = await fetch_one(
        session,
        """
        INSERT INTO chapters
            (project_id, chapter_no, title, goal_id, status, pov_character,
             word_count, state_version_before, state_version_after, recap,
             plan_version_id, length_preset)
        VALUES
            (:pid, :no, :title, :goal, 'directing', :pov, 0, 0, 0, :recap,
             :plan, :preset)
        RETURNING id
        """,
        pid=project_id,
        no=next_no,
        title=chapter_title,
        goal=(goal or {}).get("id"),
        pov=(pov or {}).get("id"),
        recap=bp.chapter_goal,
        plan=plan_id,
        preset=preset,
    )
    chapter_id = str((chapter or {}).get("id") or "")

    await _snapshot_with_chapter(
        session,
        project_id,
        payload,
        arc_summary=arc_summary,
        volume=volume,
        new_version=True,
    )
    await session.commit()

    return {
        "created": True,
        "chapter_id": chapter_id,
        "chapter_no": next_no,
        "source": "generated",
        "title": chapter_title,
    }
