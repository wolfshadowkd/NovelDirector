from __future__ import annotations

import re
from typing import Any


def _char(name: str) -> str:
    return name


def _entity(state: dict[str, Any], entity_type: str, entity_id: str | None) -> dict[str, Any]:
    if entity_type == "character":
        rows = state.get("characters", [])
    elif entity_type == "relationship":
        rows = state.get("relationships", [])
    elif entity_type == "thread":
        rows = state.get("threads", [])
    elif entity_type == "foreshadow":
        rows = state.get("foreshadows", [])
    elif entity_type == "truth_fragment":
        rows = state.get("truth_fragments", [])
    elif entity_type == "item_holding":
        rows = state.get("holdings", [])
    elif entity_type == "goal":
        rows = state.get("goal_progress", [])
    else:
        return {}
    for row in rows:
        if str(row.get("id")) == str(entity_id):
            return row
    return {}


def preview_option(option: dict[str, Any], state: dict[str, Any]) -> str:
    title = option.get("title") or "这个选择"
    contract = option.get("action_contract") or {}
    actors = [
        _entity(state, "character", a).get("name") or "某人" for a in contract.get("actors", [])
    ]
    predicted = option.get("predicted_delta") or {}
    items = predicted.get("items") or []
    beats = []
    for item in items[:4]:
        et = item.get("entity_type")
        field = item.get("field")
        to = item.get("to_value")
        if et == "character" and field == "current_goal":
            beats.append(f"{actors[0] if actors else '他'}会把目标改成“{to}”。")
        elif et == "relationship" and field in {"affinity", "trust"}:
            beats.append(f"两人的{('亲近' if field == 'affinity' else '信任')}会明显变化。")
        elif et == "thread" and field == "progress":
            beats.append("主线会向前推进一小步，但不会立刻揭底。")
        elif et == "timeline":
            summary = str((to or {}).get("summary", "一次新的行动")).rstrip("。！？!?")
            beats.append(f"时间线上会多出一件事：{summary}。")
        elif et == "foreshadow":
            beats.append("某条伏笔会被再次强调，读者会开始怀疑自己漏看了什么。")
        elif et == "truth_fragment":
            beats.append("真相会露出一个角，但还不足以拼出全貌。")
        elif et == "world":
            beats.append("雾港的危险程度会改变。")
        elif et == "knowledge":
            beats.append(f"{(to or {}).get('fact', '一条新情报')}会被记住。")
        elif et == "item_holding":
            beats.append("怀表的状态会发生变化。")
    if not beats:
        beats.append("剧情会沿着当前目标继续推进。")
    risk = option.get("risk_warning")
    tail = f"\n\n风险：{risk}" if risk else ""
    return f"【试演】{title}\n\n" + "".join(beats) + tail


_BEAT_OPENERS = {
    "hook": (
        "雾从海面漫上来，沿着石阶一级一级爬。林昭站在钟楼下，抬头看见所有指针都停在"
        "十一点五十九分。风从塔顶灌下来，带着铁锈和旧木头的气味。"
    ),
    "action": (
        "楼梯很窄，扶手被无数只手磨得发亮。老周挡在转角，酒气混着煤油灯的味道。"
        "林昭没有争辩，只是把怀表放到他面前。表盖弹开，停在十一点五十九分的指针"
        "在灯下微微发亮。"
    ),
    "revelation": (
        "钟楼的顶层比想象中空。墙上没有钟，只有十三道深浅不一的划痕。林昭伸手去数，"
        "指尖碰到石灰，落下一点白粉。第十三道划痕比其他的都新，像是今天才刻上去的。"
    ),
    "cliffhanger": (
        "就在这时，钟声响了。没有钟摆，没有齿轮，声音却从四面八方压下来。"
        "林昭的手机屏幕闪了一下，时间归零。他听见楼下传来老周的声音，"
        "那声音和十三年前一模一样。"
    ),
}

_ATMOSPHERE = (
    "雾港的夜总是这样，潮湿、安静，像有人把整座城按进水里。远处的灯塔转一圈，"
    "光扫过屋顶，又很快被雾吞掉。林昭想起妹妹失踪那晚，也是这样的天气。"
    "他下意识摸了摸口袋里的怀表，金属已经被体温焐热。"
    "街上没有行人，只有一家还亮着灯的面馆，老板正在收摊。"
)

# Neutral padding used to reach the chapter's length preset. Deliberately
# fact-free: padding must never look like a planned fact to the polish check.
_FILLERS = (
    "风从巷口拐进来，把墙上的旧告示掀开一角，又轻轻按回去。",
    "远处有人在敲什么东西，一下，两下，节奏慢得像在数时间。",
    "他停在原地，听见自己的呼吸在石墙之间来回碰了几次。",
    "石阶上积着一层薄水，踩上去会发出很轻的响声。",
    "灯光落在墙上，把裂纹照得比白天更清楚。",
    "他没有急着往前走，先把周围的动静听了一遍。",
    "空气里有铁锈味，也有海水的咸，混在一起说不上好闻。",
    "夜色把远处的轮廓压成一条线，只有钟楼还立在那里。",
)


def render_beat(
    beat: dict[str, Any],
    scene: dict[str, Any],
    state: dict[str, Any],
    spec: dict[str, Any] | None = None,
    target_words: int | None = None,
) -> str:
    beat_type = beat.get("beat_type") or "action"
    parts = [_BEAT_OPENERS.get(beat_type, _BEAT_OPENERS["action"])]

    protagonist = next(
        (c for c in state.get("characters", []) if c.get("role") == "protagonist"), None
    )
    if protagonist:
        parts.append(
            f"{protagonist.get('name', '林昭')}的目标很清楚：{protagonist.get('current_goal') or '继续往前走'}。"
            f"但他知道，钟楼不会让他如愿。"
        )

    summary = beat.get("delta_summary")
    if summary:
        parts.append(f"这一拍要发生的事很简单：{summary}")

    if spec:
        for fact in (spec.get("facts_to_present") or [])[:4]:
            et = fact.get("entity_type")
            field = fact.get("field")
            to = fact.get("to_value")
            if et == "character_goal":
                content = to.get("content") if isinstance(to, dict) else to
                parts.append(f"他在心里把下一步定了下来：{content}。")
            elif et == "character" and field in {"current_emotion", "emotion"}:
                parts.append("他的神情变了，像是终于承认了什么。")
            elif et == "relationship" and field in {"affinity", "trust"}:
                parts.append("两个人之间的距离，比刚才近了一点，也可能只是雾太浓。")
            elif et == "thread":
                parts.append("钟楼的秘密往前推进了一格，但新的问题也跟着冒出来。")
            elif et == "timeline":
                parts.append(f"后来林昭会记得这一刻：{(to or {}).get('summary', '事情从这里开始偏转')}。")
            elif et == "foreshadow":
                parts.append("墙上的划痕、袖口的白粉，这些细节暂时没有解释。")
            elif et == "truth_fragment":
                parts.append("一个念头闪过：也许被困住的不是钟楼，而是整座城。")
            elif et == "world":
                parts.append("雾更重了，远处的路灯一盏接一盏地暗下去。")
            elif et == "knowledge":
                parts.append(f"他记住了这件事：{(to or {}).get('fact', '有些细节不对劲')}。")
            elif et == "item_holding":
                parts.append("怀表在口袋里轻轻震了一下，像是回应什么。")

    parts.append(_ATMOSPHERE)

    if beat_type == "cliffhanger":
        parts.append(
            "第十三声落下之后，雾港安静得不正常。林昭低下头，看见自己的影子"
            "比刚才多了一道。"
        )
    else:
        parts.append(
            "他没有回头。钟楼在里面等着他，像一个已经等了很久的人。"
        )

    text = "\n\n".join(p for p in parts if p)
    # Pad to the per-Beat word budget (FR-ONB-08). The budget already comes from
    # `length.beat_plan()`, so padding to it makes a chapter land inside the
    # platform range instead of overshooting it: a fixed 520-word floor would
    # push a 6-Beat 番茄 chapter to ~3200 words and trip the length hard check.
    floor = max(240, int(target_words or 520))
    filler_index = 0
    while len("".join(text.split())) < floor:
        text += "\n\n" + _FILLERS[filler_index % len(_FILLERS)]
        filler_index += 1
    return text


def custom_delta(
    user_text: str,
    state: dict[str, Any],
    chapter_id: str,
    *,
    chapter_no: int = 1,
    loop_iteration: int = 1,
) -> dict[str, Any]:
    """规则模板版的 DeltaExtractor（无模型时使用）。

    旧实现把作者的原话整段写进 `character.current_goal`：作者写的是
    「林寻和陈默在末世中逃亡，重点突出…，铺垫后续…」，落库后变成主角的
    **当前目标**（评审 §2.3，库里可查）。这是把导演指令当成了角色状态。

    现在只做两件确定安全的事：记一条时间线事件、把主线往前推一点。
    角色目标一个字都不碰——作者真的要改目标，会由真实模型抽取成
    `character.current_goal` 的短句。
    """
    clean = re.sub(r"\s+", " ", user_text).strip()
    last_sort = max(
        [int(e.get("story_time_sort") or 0) for e in state.get("timeline", [])] or [0]
    )
    items: list[dict[str, Any]] = [
        {
            "seq": 1,
            "entity_type": "timeline",
            "field": "add_event",
            "to_value": {
                "summary": clean[:160],
                "story_time": f"第{chapter_no}章 自定义",
                "story_time_sort": last_sort + 1000,
                "chapter_no": chapter_no,
                "loop_iteration": loop_iteration,
            },
            "reason": "作者自定义行动",
        }
    ]
    thread = next((t for t in state.get("threads", []) if t.get("type") == "main"), None)
    if thread:
        items.append(
            {
                "seq": len(items) + 1,
                "entity_type": "thread",
                "entity_id": thread["id"],
                "field": "progress",
                "to_value": min(1.0, float(thread.get("progress") or 0) + 0.05),
                "reason": clean[:40] or "自定义行动推进主线",
            }
        )
    return {
        "source": "custom_input",
        "chapter_id": chapter_id,
        "summary": clean[:200] or "用户自定义行动",
        "items": items,
    }


def review_scores(content: str, beat_types: list[str]) -> dict[str, Any]:
    length = len(content)
    hook = 8.2 if "cliffhanger" in beat_types else 7.2
    emotion = 78.0 if length >= 1500 else 70.0
    pacing = 82.0 if length >= 1800 else 72.0
    payoff = 76.0
    ooc = 84.0
    water = 80.0 if length >= 2000 else 68.0
    pov = 86.0
    dims = {
        "hook": hook,
        "emotion_fit": emotion,
        "pacing": pacing,
        "payoff_density": payoff,
        "ooc": ooc,
        "water": water,
        "pov": pov,
    }
    total = round(sum(dims.values()) / len(dims), 1)
    return {
        "dimensions": dims,
        "total_score": total,
        "hard_checks": {
            "has_content": length > 0,
            "has_beat_map": bool(beat_types),
            # 字数硬校验不在这里给：区间由 PlatformProfile + preset 决定，
            # 只能由服务端算（见 render.review_chapter），否则两套区间会打架。
        },
        "text_checks": {
            "hook": hook >= 7.0,
            "emotion_fit": emotion >= 70,
            "pacing": pacing >= 70,
            "water": water >= 60,
        },
    }
