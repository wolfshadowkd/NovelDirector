"""系统级写作质量基线（Writing Quality Baseline）。

这是**平台固定配置**，不由 LLM 生成，也不因新建小说而重新生成。它描述的是
"任何一本商业网文都成立的最低写作质量"，与具体题材、人物、剧情无关。

三层分工必须分清，否则会退化成"到处都有一套风格规则"：

    系统级（本文件）        所有小说通用的质量原则，项目只能通过 baseline_exceptions
                            引用 rule_id 申请例外，不能改写规则本身
    项目级（Contract）      StyleAndToneGuard：这本书该写成什么样
    人物级（Bible）         CharacterProfile.voice_profile：这个人怎么说话
    场景级（Director）      SceneStyleDirectives：这一场要偏重什么

为什么单独成模块而不是塞进某个 prompt：这些规则同时要被 Narrator（预防）、
Style Auditor（诊断）、Style Editor（修复）、Final Reviewer（验收）四处引用。
写死在四处 prompt 里，改一条就要改四个地方，且必然漂移。
"""

from __future__ import annotations

#: 基线版本。升级本文件里的规则文本时必须同时改这个号——它会被写进每次
#: 正文生成的 `writing_context_version`，用来还原"这一章是按哪版规则写的"。
BASELINE_VERSION = "1.0"

#: 八条通用规则。id 是稳定契约：`StyleAndToneGuard.baseline_exceptions`
#: 只能引用这些 id，程序会校验（见 `schemas/contract_v2.py`）。
BASELINE_RULE_IDS: tuple[str, ...] = (
    "WQ-01",
    "WQ-02",
    "WQ-03",
    "WQ-04",
    "WQ-05",
    "WQ-06",
    "WQ-07",
    "WQ-08",
)

WRITING_QUALITY_BASELINE = """# Writing Quality Baseline (v1.0)

以下原则适用于所有小说，是默认的写作质量要求。

WQ-01：避免无效重复
不得为了满足字数要求重复表达已经传达的信息。新增文字应提供新的事件、信息、
人物反应、情绪变化或有效氛围。

WQ-02：避免情绪重复解释
避免通过动作、心理、情绪总结和比喻连续表达同一含义。已经充分传达的情绪，
不需要反复解释。

WQ-03：避免无效描写和修辞堆叠
描写应该服务于人物、场景、气氛、冲突或信息传递。避免为了表现文学性而堆叠
形容词、比喻和感官细节。

WQ-04：避免对白机械化和设定灌输
对白应符合人物身份、关系和当前交流目的。避免让人物使用不符合其身份的总结式
语言，也避免通过生硬对白向读者灌输已经可以自然呈现的设定。

WQ-05：保持人物表达的自然差异
允许自然的停顿、打断、犹豫、误解、回避和不完整表达。不要强迫所有人物使用
完整、流畅、逻辑严密的表达方式。

WQ-06：避免句式与段落模式机械重复
避免在相邻段落中连续使用高度相似的句式、转折、排比和收尾结构。

WQ-07：避免过度解释
不要替读者反复解释已经能够从人物行动、对白和情节中理解的信息。不要在动作、
描写和心理活动之后再次重复总结同一含义。

WQ-08：避免强制戏剧化
不要求每个段落都制造反转、高潮、金句或情绪总结。允许平实的叙事、必要的停顿
和自然的场景过渡。

## General Application Rules

1. 上述规则是默认写作原则，不是绝对的语言禁令。
2. 当重复、修辞、心理描写和特殊句式具有明确的叙事目的时，可以保留。
3. 必须尊重当前项目的 StyleAndToneGuard。
4. 不得为了满足通用规则而损害题材特征、人物个性和剧情表达。
5. 不得改变已确认的 Canon、剧情事实、人物行为和事件因果。
6. 不得机械地将一种表达方式替换为另一种固定模板。
"""


__all__ = [
    "BASELINE_RULE_IDS",
    "BASELINE_VERSION",
    "WRITING_QUALITY_BASELINE",
]
