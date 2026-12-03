"""质量闸门（v4.0 P0-4）：二值清单 + 代码层判定 + 失败分层路由。

三个缺陷，全部有日志证据：

    缺陷 1  LLM 挂了就判通过     `_fallback_review()` 返回 overall_pass=True + 全 8 分
    缺陷 2  闸门不拦             两轮不过照样 `status="finalized"`，调用方当成功
    缺陷 3  Editor 只会删        7 条修改指令全是"删除/合并/压缩"，于是把 3 个空转
                                 回合拼成一章——比不过审更糟

根因是"用 0~10 分做判定"。分数会漂移（日志里同一份稿 6→7），而 `passed: bool`
加上必须能在正文里检索到的证据，是不可辩驳的。

第二层根因是**病灶与手术台不匹配**：9 条检查分布在三个层级，原方案把它们统统
丢给 Editor。Reviewer 报"节奏注水、事件为 0"，Editor 收到后只能删 7 处比喻——
因为 Editor 只有正文，没有权力改蓝图。所以必须有 `ROUTE`。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.services.length import accept_band

__all__ = [
    "CHECKLIST",
    "CODE_CHECKS",
    "HARD_CHECKS",
    "LENGTH_CHECK_ID",
    "LENGTH_CHECK_QUESTION",
    "ROUTE",
    "STYLE_CHECKLIST",
    "STYLE_CHECK_ID",
    "STYLE_CHECK_QUESTION",
    "UNANSWERED_EVIDENCE",
    "build_checklist_prompt",
    "build_style_checklist_prompt",
    "check_metrics_into_items",
    "decide",
    "evidence_failures",
    "length_check",
    "route",
    "style_check",
    "validate_evidence",
]

#: 固定 9 条。每条都必须能用"是/否 + 原文证据"回答——不能回答的检查项不该存在。
#:
#: 字数（`C10_length`）故意**不在**这里：它是数出来的，不是读出来的。见 `length_check()`。
CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "check_id": "C1_hook",
        "question": "章末最后 100 字，读者是否知道「下一步会有什么危险、还有多久」？",
    },
    {
        "check_id": "C2_agency",
        "question": "主角本章是否主动做了一个有代价的选择（不是被动遭遇）？",
    },
    {
        "check_id": "C3_event",
        "question": "本章是否发生了 ≥3 个状态位移（目标受阻 / 主动选择 / 付出代价 / 位置或立场改变）？",
    },
    {
        "check_id": "C4_mechanism",
        "question": "核心机制（金手指/回溯/系统/异能）是否显形 ≥1 次，且写出了它的代价？",
    },
    {
        "check_id": "C5_voice",
        "question": "是否存在「换个人说也一样」的对白？若存在则判 false。",
    },
    {
        "check_id": "C6_repeat",
        "question": "是否有任何动作 / 台词 / 比喻在章内重复出现 ≥2 次？若存在则判 false。",
    },
    {
        "check_id": "C7_prop",
        "question": "本章「必须出现的具体物」清单里，是否至少出现 2 个？",
    },
    {
        "check_id": "C8_pov",
        "question": "是否出现视角越界（写了非 POV 人物的内心）？若存在则判 false。",
    },
    {
        "check_id": "C9_leak",
        "question": "是否提前透露了 secrecy_guards 里禁止透露的内容？若存在则判 false。",
    },
    {
        "check_id": "C12_ai_smell",
        "question": (
            "正文是否存在可直接定位的 AI 腔句子（情绪先演后解释、总结式金句收尾、"
            "机械排比、抽象形容词堆叠）？若存在，引用原句；无法定位则判 true。"
        ),
    },
    {
        "check_id": "C13_style_quality",
        "question": (
            "本章的文风是否仍能读出作者本人的口吻（而不是可套在任何一本同题材书上）？"
            "若整章读下来可以逐段换成另一本书而不违和，判 false。"
        ),
    },
)

#: 由**代码**计算、不放进 `CHECKLIST` 问模型的检查项。
#:
#: C10 已经立了先例（字数数出来，不问模型）。C11 同理：比喻密度与对白占比在
#: `quality/metrics.py` 里能精确算出来，交给模型判断只会得到第二个"字数护栏"——
#: 一个可数的指标，配一个不可数的裁判。C12 不同：判断一句"钱像水一样少了"是
#: 情绪先演后解释还是有效比喻，需要上下文，只能问模型。
CODE_CHECKS = {"C10_length", "C11_style"}

#: 模型漏答某条清单时填的证据占位。它**不是**引用，别拿去做正文检索：
#: 否则"模型没回答"会被判成"编造证据"，白跑一轮补问再 fail-closed。
UNANSWERED_EVIDENCE = "（未回答）"

#: C11 的阈值来源：**只认**项目级的 `StyleAndToneGuard.thresholds`。
#: 没配置 = 作者没有对这本书提这个要求 = 不判（不拿平台默认值偷偷拦稿）。
#: 平台默认模板在 `metrics.DEFAULT_STYLE_THRESHOLDS`，只在建契约时预填。
STYLE_CHECK_ID = "C11_style"
STYLE_CHECK_QUESTION = "正文的比喻密度与对白占比是否落在项目风格阈值内？"

#: 追加在 9 条之后的 4 条（C10 字数由代码补、C11 指标由代码补、C12 AI 腔、
#: C13 文风可识别度）。不并进 `CHECKLIST` 主表，是为了让老版本的评审器少答
#: 几条时仍然可用；新版本通过 `build_style_checklist_prompt()` 拿全 13 条。
STYLE_CHECKLIST: tuple[dict[str, str], ...] = tuple(
    item
    for item in CHECKLIST
    if item["check_id"] in ("C12_ai_smell", "C13_style_quality")
)


def build_style_checklist_prompt() -> str:
    """风格审校环节专用的清单：只问那两条问模型才能答的事。

    C10/C11 是数出来的，不问模型（`CODE_CHECKS`）。所以这一环**只加一个问题，
    不是六个维度**——"情绪重复/修辞堆叠/对白机械化/过度解释/句式重复/注水"
    这六类在提示词里是判定依据，不是六次独立调用。
    """
    lines = [f"- {item['check_id']}：{item['question']}" for item in STYLE_CHECKLIST]
    return (
        "## 逐项检查（每条只回答是/否，并给出正文原文证据）\n"
        + "\n".join(lines)
        + "\n\n## 输出格式\n"
        '{"checks": [{"check_id": "C12_ai_smell", "passed": false, '
        '"evidence": "正文原文片段（≤60字）", "fix": "可执行的修改指令"}], '
        '"rewrite_brief": {"must_cut": ["必须删掉的重复桥段"], '
        '"must_change": ["必须从解释改成动作的段落"]}}\n\n'
        "只有存在具体且影响阅读质量的问题时才判 false。"
    )

#: 硬项：任意一项 false 就不能 PASS
#:
#: `C10_length` 是**代码数出来**的，不在 `CHECKLIST` 里问模型——"1791 字"是可数的，
#: 问模型只会得到漂移的答案。但它和 C1~C4 一样是硬项：平台按字数结算，字数不够
#: 的章节不是"写得紧凑"，是没法发。
HARD_CHECKS = {"C1_hook", "C2_agency", "C3_event", "C4_mechanism", "C10_length"}

#: 病灶 → 手术台。取最上游的一层：蓝图改得动的事，不要交给 Editor 硬凑。
#:
#: `C5_voice` 与 `C10_length` 曾经都路由到 `editor`，这是错的：
#:   C5 是"换个人说也一样"，根因是没有给这个角色独立的声线（Bible），
#:      Editor 拿到正文后只能凭猜改台词，改完还是同一个人；
#:   C10 是"事件不够/篇幅没撑开"，根因是 beat 配额不对（Director 层），
#:      Editor 的职责是删除与压缩，补戏会让事件凭空出现。
#: 两者都需要带着病灶重新生成，不是编辑现有文字。
ROUTE: dict[str, str] = {
    "C3_event": "blueprint",
    "C4_mechanism": "blueprint",
    "C1_hook": "blueprint",
    "C2_agency": "director",
    "C9_leak": "director",
    "C6_repeat": "editor",
    "C7_prop": "editor",
    "C8_pov": "editor",
    "C5_voice": "bible",
    "C10_length": "director",
    "C11_style": "editor",
    "C12_ai_smell": "editor",
    "C13_style_quality": "editor",
}

#: 字数检查的固定 id / 问题。前端按 id 出人话标签，改 id 等于改契约。
LENGTH_CHECK_ID = "C10_length"
LENGTH_CHECK_QUESTION = "本章字数是否落在目标的可接受区间内（目标 ±10%）？"


def length_check(
    words: int,
    *,
    target_words: int,
    accept_min: int = 0,
    accept_max: int = 0,
) -> dict[str, Any]:
    """字数判定：**代码数，不问模型**。

    这是这套闸门里最容易被假通过的一条：模型读完 1200 字的一章，很容易说
    "节奏紧凑、信息密度高"，而平台只认字数。所以它不进 9 条清单，而是在模型
    答完之后由代码补一条，`decide()` 照样把它算进硬项。

    **判定区间是"目标 ±10%"，不是平台区间**（2026-11-28）：作者把单章定成
    2500 时，2707 字只多 8%，属于"大约 2500 字"，不该被判超限要求删稿；
    而 2000 字差目标 20%，反倒该判不足。`accept_min/accept_max` 由
    `length.accept_band()` 算好传进来；没传就按目标现算（老调用点不必改）。

    返回 `CheckItem` 的形状（dict），由调用方转成模型对象——`gate.py` 不依赖
    pydantic schema，保持这个模块可以单独测试。
    """
    target = int(target_words or 0)
    low = int(accept_min or 0)
    high = int(accept_max or 0)
    if low <= 0 or high <= 0:
        low, high = accept_band(target)
    if high <= 0:
        # 没有目标也没有区间 = 没有字数计划，不该凭空判不合格。
        return {
            "check_id": LENGTH_CHECK_ID,
            "question": LENGTH_CHECK_QUESTION,
            "passed": True,
            "evidence": "",
            "fix": "",
        }

    band = f"目标 {target or high} 字，可接受 {low}–{high}"

    if low <= words <= high:
        return {
            "check_id": LENGTH_CHECK_ID,
            "question": LENGTH_CHECK_QUESTION,
            "passed": True,
            "evidence": "",
            "fix": "",
        }

    if words < low:
        need = max(0, target - words) if target > 0 else max(0, low - words)
        evidence = f"实际 {words} 字，{band}"
        fix = (
            f"还差约 {need} 字到目标。补新的动作、对话与冲突把篇幅写开，"
            "不许用环境描写、心理独白、排比和比喻凑字数。"
        )
    else:
        over = words - high
        evidence = f"实际 {words} 字，{band}"
        fix = f"超出上限 {over} 字：删重复桥段与空转描写，**不要删事件**。"

    return {
        "check_id": LENGTH_CHECK_ID,
        "question": LENGTH_CHECK_QUESTION,
        "passed": False,
        "evidence": evidence,
        "fix": fix,
    }

def _style_guard_dict(contract: Any) -> dict[str, Any]:
    """取出 contract 里的 `style_and_tone_guard`（pydantic 模型或 dict 都接受）。"""
    if contract is None:
        return {}
    if isinstance(contract, dict):
        raw = contract.get("style_and_tone_guard") or {}
    else:
        raw = getattr(contract, "style_and_tone_guard", None) or {}
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump(mode="json")
    return raw if isinstance(raw, dict) else {}


#: 从最上游到最下游。`narrator` 与 `bible` 缺了它们的时候，`route()` 算出的
#: 名字在调用方不存在对应出口，409 承诺"可重出该层"而 API 无此端点。
_LEVEL_ORDER = ("bible", "blueprint", "director", "narrator", "editor")


def style_check(
    text: str,
    *,
    chapter_type: str = "mixed",
    contract: Any = None,
    event_count: int | None = None,
) -> dict[str, Any]:
    """比喻密度 + 对白占比：**代码算，不问模型**。返回 `CheckItem` 形状。

    阈值优先级：`contract.style_and_tone_guard.thresholds`（项目级，已确认）>
    `metrics` 里的 defaults（平台默认值）。两者只取其一，不合并——合并会让
    "作者把对白下限从 22% 改成 15%" 这件事在实际行为上不生效。

    没有 threshold 就是"没有配置"：判 passed=True 而不是拿平台默认值偷偷覆盖，
    否则新建的项目会在作者没确认风格前先被一套硬编码规则拦一次稿。
    """
    from app.services.quality.metrics import metrics as _metrics

    guard = _style_guard_dict(contract)
    thresholds = guard.get("thresholds") or {}
    chapter_type_key = (chapter_type or "mixed").lower()
    spec = thresholds.get(chapter_type_key) or thresholds.get("default") or {}
    simile_cap = spec.get("simile_per_500")
    dialogue_floor = spec.get("dialogue_ratio")

    stats = _metrics(text)
    problems: list[str] = []
    if simile_cap is not None and float(stats["simile_per_500"]) > float(simile_cap):
        problems.append(
            f"每 500 字 {stats['simile_per_500']:.1f} 个比喻，超出上限 {float(simile_cap):.1f}"
        )
    if dialogue_floor is not None and float(stats["dialogue_ratio"]) < float(dialogue_floor):
        problems.append(
            f"对白占比 {stats['dialogue_ratio'] * 100:.0f}%，"
            f"低于下限 {float(dialogue_floor) * 100:.0f}%"
        )

    if not problems:
        return {
            "check_id": STYLE_CHECK_ID,
            "question": STYLE_CHECK_QUESTION,
            "passed": True,
            "evidence": (
                f"每 500 字 {stats['simile_per_500']:.1f} 个比喻，"
                f"对白占比 {stats['dialogue_ratio'] * 100:.0f}%"
            ),
            "fix": "",
        }
    return {
        "check_id": STYLE_CHECK_ID,
        "question": STYLE_CHECK_QUESTION,
        "passed": False,
        # 这一条的证据是数出来的，不是抄的原文：evidence_failures 会跳过 CODE_CHECKS。
        "evidence": "；".join(problems),
        "fix": (
            "删掉只服务于修辞、不服务于人物/场景/冲突的比喻；把省下的篇幅换成"
            "人物之间的对白。对白承担事件最省字，但不要用对白解释设定。"
        ),
    }


def decide(failed: Iterable[str]) -> str:
    """由失败项算 verdict。**不交给模型**——它没有立场说"虽然没事件但可以过"。"""
    failed = set(failed)
    if not failed:
        return "PASS"
    # 没有钩子或没有事件：不是改稿能救的，重写整章
    if failed & {"C1_hook", "C3_event"}:
        return "REJECT"
    if failed & HARD_CHECKS:
        return "REWRITE"
    return "REWRITE" if len(failed) >= 2 else "PASS"


def route(failed: Iterable[str]) -> str:
    """取最上游的一层。改得动蓝图就别让 Editor 去凑。"""
    levels = {ROUTE[c] for c in set(failed) if c in ROUTE}
    for level in _LEVEL_ORDER:
        if level in levels:
            return level
    return "editor"


def validate_evidence(checks: list[Any], text: str) -> list[str]:
    """未通过的项必须给出正文里真实存在的证据。

    这一条直接消灭"评分漂移"：编一个不存在的原文片段，整份 review 判无效。

    但"逐字命中"必须对**片段**做，不能对整条引用做。`C6_repeat` 问的是「同一
    动作/台词/比喻是否重复 ≥2 次」，要判 false 就必须引用**两处**原文；两处不
    相邻时模型只能用「……」并成一条，整串逐字检索必然命中不了。2026-11-26 的
    日志里，一份 440s+62s 的有效审查就是这么被判死的——证据
    `指甲缝里全是灰。……指甲缝里又嵌进了灰` 两段原文都在正文里，只因为中间的
    省略号，`reviewer_v2` 整章重跑了一遍。
    """
    return [item["message"] for item in evidence_failures(checks, text)]


#: 检索前先剥掉的字符：各类空白与引号。模型常把正文的「“”」写成 `"`，或在中英
#: 标点之间塞空格；这些差异不该让一条真证据判死。
_IGNORED_CHARS = str.maketrans("", "", " \t\r\n\u3000\u00a0\"'“”‘’「」『』")
#: 省略号 / 断句：把一条引用切成若干"必须各自连续存在"的片段。
_EVIDENCE_SPLIT = re.compile(r"…+|\.{3,}|[。！？；!?;]+")
#: 短于这个长度的片段不单独校验（"他说" 这种到处都有，校验没有意义）。
_MIN_FRAGMENT = 6
#: 单条探针最多取前 N 字：模型抄 60 字时末尾常有一个字抄错。
_MAX_PROBE = 30


def _normalize_evidence(text: str) -> str:
    return (text or "").translate(_IGNORED_CHARS)


def _evidence_probes(evidence: str) -> list[str]:
    """把一条证据拆成若干必须逐字命中的探针。

    单句引用 → 一个探针（取前 30 字，容忍尾部抄错）。
    用省略号/句号拼起来的多段引用 → 每段一个探针，**全部**命中才算有效。
    这样"编造原文"照样判死（任一段检索不到就失败），而"把两处真实原文并成一条"
    不再被误杀。
    """
    normalized = _normalize_evidence(evidence).strip()
    if not normalized:
        return []
    fragments = [p for p in _EVIDENCE_SPLIT.split(normalized) if len(p) >= _MIN_FRAGMENT]
    if len(fragments) >= 2:
        return [p[:_MAX_PROBE] for p in fragments]
    return [normalized[:_MAX_PROBE]]


def evidence_probes(evidence: str) -> list[str]:
    """公开版 `_evidence_probes`：把一条证据拆成若干必须逐字命中的片段。

    定点改写要用它：评审常把两处原文用「；」拼成一条证据，模型照着拼出来的
    字符串去找锚点必然找不到——拆开之后每段才是一个可定位的锚点。
    """
    return _evidence_probes(evidence)


def evidence_failures(checks: list[Any], text: str) -> list[dict[str, str]]:
    """逐条校验证据，返回 `[{check_id, evidence, message}]`。

    比 `validate_evidence` 多带两个字段，供「只重问出错的那几条」使用：
    `evidence` 是模型自己写的原文引用，`message` 是给人看的原因。
    """
    haystack = _normalize_evidence(text)
    failures: list[dict[str, str]] = []
    for check in checks:
        if getattr(check, "passed", True):
            continue
        cid = str(getattr(check, "check_id", "?"))
        if cid in CODE_CHECKS:
            # C10/C11 的证据是数出来的（"实际 1200 字"），不在正文里。
            # 以前 C10 靠调用方"补完再校验"的顺序绕开，C11 进来后必须显式跳过。
            continue
        evidence = (getattr(check, "evidence", "") or "").strip()
        if evidence == UNANSWERED_EVIDENCE:
            # 模型压根没答这一条：它已经按 false 记着了，不该再当成"引用不到"。
            continue
        probes = _evidence_probes(evidence) if evidence else []
        if not probes:
            failures.append(
                {"check_id": cid, "evidence": evidence, "message": f"{cid} 未给证据"}
            )
            continue
        missing = [p for p in probes if p not in haystack]
        if missing:
            failures.append(
                {
                    "check_id": cid,
                    "evidence": evidence,
                    "message": f"{cid} 的证据在正文中不存在：{missing[0]!r}",
                }
            )
    return failures


def build_checklist_prompt(
    *,
    required_material: list[str] | None = None,
    secrecy_items: list[str] | None = None,
    metrics_block: str = "",
) -> str:
    """把 9 条清单渲染成提示词。清单是常量，模型只需要逐条回答。

    输出格式里**没有** `scores`。以前这里有，而 system prompt 的铁律 1 写的是
    「不要打分，不要给总体评价。分数会漂移，是与非不会」——同一份请求里既禁止
    又要求，小模型会在 `<think>` 里反复核对"到底要不要打分"，日志里那次
    32,766 思考 token 的截断就有它一份。判定已经全交给 `decide()`，分数只剩
    趋势展示，不值得为它制造一处自相矛盾。
    """
    lines = []
    for item in CHECKLIST:
        lines.append(f"- {item['check_id']}：{item['question']}")
    extra = ""
    if required_material:
        extra += f"\n本章必须出现的具体物（C7 用）：{'、'.join(required_material)}"
    if secrecy_items:
        extra += f"\n本章禁止透露的内容（C9 用）：{'；'.join(secrecy_items)}"
    if metrics_block:
        extra += f"\n\n{metrics_block}"
    return (
        "## 逐项检查（每条只回答是/否，并给出正文原文证据）\n"
        + "\n".join(lines)
        + extra
        + """

## 输出格式
{"checks": [{"check_id": "C1_hook", "passed": false, "evidence": "正文原文片段（≤60字）", "fix": "可执行的修改指令"}],
 "rewrite_brief": {"must_add": ["必须新增的事件，写清谁想要什么→谁阻止→结果→付出什么"],
                   "must_cut": ["必须删掉的重复桥段"],
                   "must_change": ["必须从说明改成动作的段落"]}}

判定由系统按你的检查结果计算，你不需要输出 verdict。
passed=true 的项 evidence 可以留空；passed=false 的项**必须**引用正文原文，否则整份结果作废。"""
    )


def check_metrics_into_items(metrics: dict[str, Any]) -> list[str]:
    """把客观指标翻译成"提示"，不是判定。

    指标只用来给模型一个事实基准（1791 汉字、24 个比喻、19% 对白），
    它不该自己决定过不过——"比喻密度高"在抒情章是合理的。
    """
    hints: list[str] = []
    if metrics.get("hanzi"):
        hints.append(f"全章 {metrics['hanzi']} 汉字（平台计 {metrics.get('platform_words', 0)} 字，含标点）")
    if metrics.get("simile_per_500") is not None:
        hints.append(f"每 500 字 {metrics['simile_per_500']:.1f} 个比喻")
    if metrics.get("dialogue_ratio") is not None:
        hints.append(f"对白占比 {metrics['dialogue_ratio'] * 100:.0f}%")
    if metrics.get("events") is not None:
        hints.append(f"timeline 事件 {metrics['events']} 个")
    return hints
