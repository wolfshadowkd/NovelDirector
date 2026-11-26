"""冷读者节点（v4.0 P0-5）。

为什么它比 Reviewer 更该有否决权：Reviewer 拿到了蓝图、契约、路标，它天然会问
"有没有踩到路标"，而不是"我想不想看下一章"。**蓝图可以骗过编辑，骗不过读者。**

所以 ColdReader 的输入只有：正文 + 上一章最后 200 字 + 读者画像。
不给设定、不给大纲、不给契约——它只能凭读到的字做判断。

它的三个 REJECT 条件（读不出冲突 / 读不出事件 / 不想点下一章）恰好是诊断里
"本章事件数 0"的三个侧面：同一个病灶，两种测量方式互相印证。
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.cold_reader")

__all__ = ["ColdReaderOutput", "COLD_READER_SYSTEM_PROMPT", "run_cold_reader", "cold_verdict"]


COLD_READER_SYSTEM_PROMPT = """你是一个刚在地铁上打开这本书的普通读者。你不知道任何设定，只读这一章。

请诚实回答，不要客气，也不要揣测作者想写什么：
1. 读到第 300 字，你会继续读吗？（1=立刻退出，5=放不下）
2. 用一句话说出这章发生了什么。（说不出来就写"说不出来"）
3. 主角想要什么？谁或什么在阻止他？（答不出就写"不知道"）
4. 你想点下一章吗？（1=不会，5=立刻点）
5. 指出最多 3 句"像 AI 写的"的原文，必须逐字引用。
6. 哪一段你想跳过？引用它的第一句。

不要评价文笔，不要给建议，只回答你的真实反应。

## 输出 JSON
{"continue_after_300": 1, "one_line_summary": "", "protagonist_want": "",
 "opposition": "", "binge_intent": 1, "ai_smell_quotes": [], "skip_quotes": [], "why": ""}"""


class ColdReaderOutput(BaseModel):
    """冷读者的第一反应。注意它没有任何"应该怎么写"的字段——那是别人的工作。"""

    continue_after_300: int = Field(default=1, ge=1, le=5)
    one_line_summary: str = ""
    protagonist_want: str = ""
    opposition: str = ""
    binge_intent: int = Field(default=1, ge=1, le=5)
    ai_smell_quotes: list[str] = Field(default_factory=list)
    skip_quotes: list[str] = Field(default_factory=list)
    why: str = ""
    verdict: str = ""


def cold_verdict(output: ColdReaderOutput) -> str:
    """判决规则。写在代码里，不交给模型——它没有立场说"虽然读不懂但写得挺好"。"""
    if output.binge_intent <= 2:
        return "REJECT"
    if output.protagonist_want.strip() in ("不知道", "") or output.opposition.strip() in (
        "不知道",
        "",
    ):
        return "REJECT"  # 读者读不出冲突 = 没有冲突
    if output.one_line_summary.strip() in ("说不出来", ""):
        return "REJECT"  # 读者读不出事件 = 没有事件
    if len(output.ai_smell_quotes) >= 3:
        return "REWRITE"
    if output.continue_after_300 <= 3:
        return "REWRITE"
    return "PASS"


async def run_cold_reader(
    session: AsyncSession,
    *,
    chapter_text: str,
    previous_tail: str = "",
    reader_profile: str = "",
    user_id: str | None = None,
) -> ColdReaderOutput:
    """读一遍正文，给出读者反应。

    模型不可用时返回 **REJECT**：一个没被读者读过的章节不该被当作可发布。
    这与 Reviewer 的 fail-closed 是同一条原则——降级可以，不可逆的那一步必须被拦住。
    """
    prev = (previous_tail or "").strip()[-200:]
    prev_block = f"\n## 上一章最后一段（你刚读完的）\n{prev}\n" if prev else ""
    profile_block = f"\n## 你是一个这样的读者\n{reader_profile}\n" if reader_profile else ""

    user_prompt = f"""{profile_block}{prev_block}
## 本章正文（完整，无删减）
{chapter_text}
"""

    def _fail_closed(reason: str) -> ColdReaderOutput:
        logger.error("ColdReader 无法完成阅读，按 REJECT 处理：%s", reason)
        return ColdReaderOutput(
            continue_after_300=1,
            one_line_summary="说不出来",
            protagonist_want="不知道",
            opposition="不知道",
            binge_intent=1,
            why=f"（冷读者未完成阅读：{reason[:40]}）",
            verdict="REJECT",
        )

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="cold_reader",
            task_name="冷读者试读 (ColdReader)",
            messages=[
                {"role": "system", "content": COLD_READER_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="cold_reader_v1",
            prompt_version="v1.0",
            temperature=0.4,
            max_tokens=4096,
            no_think=True,
            response_format={"type": "json_object"},
        )
    except Exception as exc:  # noqa: BLE001
        return _fail_closed(str(exc))

    raw: Any = response.parsed_json if response else None
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if not isinstance(raw, dict):
        if response is not None and response.provider == "fake":
            return _fail_closed("provider=fake，没有真实读者反馈")
        return _fail_closed("模型没有返回可解析的读者反馈")

    try:
        output = ColdReaderOutput.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        return _fail_closed(f"读者反馈结构不合法：{exc}")

    output.verdict = cold_verdict(output)
    return output
