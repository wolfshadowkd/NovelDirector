"""沙盒规划器：从已确认的 Kernel / Genesis / Bible / Contract / Architecture 组装舞台。

规划阶段只回答四个问题，不回答「第几章发生什么」：

1. 这个舞台在哪、为什么走不出去（`boundary`）；
2. 满足什么客观条件才能离开（`exit_condition`）；
3. 在场哪 2~3 方在抢同一个东西，它们遇到偏离常规会怎么反应（`active_forces`）；
4. 哪只钟不等人、路上藏了哪些可被发现的异常（`clocks` / `clue_pool` / `triggers`）。

模型给的任何一条如果落成「第 N 章必须……」这种章号承诺，都会在规整时被丢掉：
那是剧情规划，不是局势。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.sandbox import (
    Sandbox,
    SandboxClock,
    SandboxClue,
    SandboxForce,
    SandboxTrigger,
    TriggerCondition,
)
from app.core.errors import HardValidationFailed
from app.core.model_config import model_config_manager
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import render_block

logger = logging.getLogger("noveldirector.sandbox_planner")

#: 章号承诺：「第 3 章」「第三章之后」。一旦出现，说明模型在写剧情规划。
_CHAPTER_PROMISE = re.compile(r"第\s*[0-9一二三四五六七八九十百]+\s*章")

SANDBOX_SYSTEM_PROMPT = """你是一名互动叙事舞台设计师（Situation Designer）。

## 你在设计什么
你**不写剧情大纲**，也不规划「第几章发生什么」。你只设计一个**会自己运转的舞台**：
主角此刻被困在一个有明确边界的局里，场上几方各有想要的东西，外面还有一只
不等人就会到期的钟，路上散落着几处可以被发现、也可以被错过的异常。

主角怎么走、走向哪、要不要按规则玩，全部由作者在导演台临场决定。你的舞台
只回答一个问题：**他无论怎么走，都会撞上一个有分量的选择。**

## 硬规则
1. 禁止章号承诺。凡是「第 3 章必须……」「最后一章会……」都是剧情规划，直接删掉。
2. 边界必须是物理或规则上的，可感知、可验证：「出口被三道独立的锁封死」「越过某条界线就触发已声明的后果」。
   禁止「气氛压抑」「未知危险」这类不可判定的描述。
3. 出口条件必须客观可判定：满足什么，主角才能进入下一舞台。
   例如「拿到可验证的通行凭证」「某个已登记的危险源被解除一次」。不要写「变得更强」「认清真相」。
4. 在场势力 2~3 个。每个只写：欲望（要什么，且与主角冲突）、行动法则（遇到偏离常规怎么反应）、
   能被打的地方。不写生平履历，不写它一定在第几章出现。
5. 时钟：至少一只。它必须写明**什么行为推进它**（犹豫 / 回避核心冲突 / 踩红线 / 浪费时间），
   以及到期发生什么具体坏结果。不要写「随着剧情推进」。
6. 线索 2~3 条。每条写：它看起来是什么（一个能写进正文的可见异常）、查到它会知道什么、
   什么行动能碰到它。不要写「第几章揭示」——作者没查到，它就换一种更危险的方式延后出现。
7. 触发器只写状态条件，不写章号：「某个可累计的条件达到阈值 → 解锁下一阶段的权限」。
8. 不得新增人物或世界规则：只引用 Bible / Genesis 里已有的名字与设定（`force_id` 用 Bible 的 character_id）。
9. 不得提前透支本卷之后的重大转折。

## 输出 JSON（只输出对象，禁止 Markdown）
{
  "name": "舞台名（12 字内，具体地点感）",
  "boundary": "走不出去的物理/规则边界",
  "exit_condition": "客观可判定的通关条件",
  "active_forces": [
    {
      "force_id": "Bible 里的 character_id",
      "name": "具名",
      "want": "它要什么（与主角冲突）",
      "behavior": "遇到偏离常规的行动会怎么反应",
      "weakness": "主角可以打的地方"
    }
  ],
  "clocks": [
    {
      "clock_id": "clk_01",
      "name": "具名倒计时",
      "kind": "countdown",
      "total_steps": 4,
      "visible_signal": "读者怎么看到它在走",
      "on_expire": "到期发生什么具体坏结果",
      "ticks_on": ["犹豫", "回避", "浪费时间"],
      "tick_amount": 1
    }
  ],
  "clue_pool": [
    {
      "clue_id": "clue_01",
      "surface": "看起来是什么（可写进正文的可见异常）",
      "reveals": "查到它会知道什么",
      "discoverable_by": ["调查", "观察", "触摸"]
    }
  ],
  "triggers": [
    {
      "trigger_id": "trg_01",
      "name": "达到某个累计条件后开启下一阶段",
      "when": [{"kind": "counter", "key": "cumulative_condition", "op": "gte", "value": 3}],
      "then": "条件满足时发生什么",
      "once": true
    }
  ]
}"""


def _text(value: Any, limit: int = 400) -> str:
    text = str(value or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def _drop_chapter_promise(text: str) -> str:
    """含章号承诺的字段直接丢掉：那是剧情规划，不是局势。"""
    if not text:
        return ""
    if _CHAPTER_PROMISE.search(text):
        return ""
    return text


def _user_prompt(
    *,
    kernel: dict[str, Any],
    genesis: dict[str, Any],
    bible: dict[str, Any],
    contract: dict[str, Any] | None,
    architecture: dict[str, Any] | None,
    previous_sandbox: Sandbox | None,
) -> str:
    parts = [
        "请为这本书设计**当前这一个舞台**（不是全书大纲）。",
        f"## Story Kernel\n{render_block(kernel)[:6000]}",
        f"## Genesis（t=0 开局状态）\n{render_block(genesis)[:6000]}",
        f"## Story Bible\n{render_block(bible)[:12000]}",
    ]
    if contract:
        parts.append(f"## 创作规则（Contract）\n{render_block(contract)[:6000]}")
    if architecture:
        parts.append(f"## 叙事架构\n{render_block(architecture)[:8000]}")
    if previous_sandbox:
        parts.append(
            "## 上一个舞台（已离开）\n"
            f"边界：{previous_sandbox.boundary}\n"
            f"出口条件：{previous_sandbox.exit_condition}\n"
            "新舞台必须从上一个舞台的**实际结局**出发（谁活着、谁被得罪、能力到几级都由"
            "运行时状态决定，不要假设）。"
        )
    parts.append(
        "只输出这一个舞台的 JSON 对象。不要规划章节，不要写任何「第几章」的承诺。"
    )
    return "\n\n".join(parts)


def _forces_from_pressure(pressure_canon: dict[str, Any]) -> list[SandboxForce]:
    """没有模型时的兜底：把压力法则里的对手直接搬成在场势力。"""
    forces: list[SandboxForce] = []
    for index, item in enumerate(pressure_canon.get("antagonists") or []):
        if not isinstance(item, dict):
            continue
        force_id = str(item.get("antagonist_id") or f"force_{index + 1}")
        forces.append(
            SandboxForce(
                force_id=force_id,
                name=str(item.get("name") or force_id),
                want=str(item.get("want") or ""),
                behavior="；".join(str(m) for m in item.get("method_pool") or []),
                weakness=str(item.get("weakness") or ""),
                antagonist_ref=force_id,
            )
        )
    return forces


def _clocks_from_pressure(pressure_canon: dict[str, Any]) -> list[SandboxClock]:
    clocks: list[SandboxClock] = []
    for index, item in enumerate(pressure_canon.get("clock_pool") or []):
        if not isinstance(item, dict):
            continue
        clocks.append(
            SandboxClock(
                clock_id=str(item.get("clock_id") or f"clk_{index + 1}"),
                name=str(item.get("name") or ""),
                kind="countdown",
                total_steps=4,
                visible_signal=str(item.get("visible_signal") or ""),
                on_expire=str(item.get("on_expire") or ""),
                ticks_on=["犹豫", "回避", "浪费时间", "无效试探"],
            )
        )
    return clocks


def _fallback_sandbox(
    *,
    kernel: dict[str, Any],
    bible: dict[str, Any],
    pressure_canon: dict[str, Any] | None,
) -> Sandbox:
    """没有模型时的确定性舞台：边界取 Genesis 的地点，势力取压力法则，钟取钟池。"""
    canon = pressure_canon or {}
    forces = _forces_from_pressure(canon)
    clocks = _clocks_from_pressure(canon)
    if not clocks:
        clocks = [
            SandboxClock(
                clock_id="clk_01",
                name="局势收紧",
                kind="countdown",
                total_steps=4,
                visible_signal="每犹豫一次，环境收紧一格",
                on_expire="局面失控：这一关以失败收场，主角付出不可逆代价",
                ticks_on=["犹豫", "回避", "浪费时间"],
            )
        ]
    title = str(((kernel or {}).get("story_identity") or {}).get("title") or "本卷开场")
    return Sandbox(
        name=_text(title, 24) or "当前舞台",
        boundary="主角此刻所在的空间：离开它之前无法继续。",
        exit_condition="满足舞台边界给出的客观条件后离开（flag:exit_ready）",
        active_forces=forces,
        clocks=clocks,
        clue_pool=[],
        triggers=[],
    )


def normalize_sandbox(raw: Any, *, fallback: Sandbox | None = None) -> tuple[Sandbox, list[str]]:
    """把模型输出收成合法舞台；返回 `(sandbox, problems)`，不抛错。

    收口原则：**宁可少一条，也不收一条会把剧情写死的**。含章号承诺的边界、
    出口条件、时钟到期结果会被丢弃并报告，而不是悄悄收下。
    """
    problems: list[str] = []
    item = raw if isinstance(raw, dict) else {}
    if not item and fallback is not None:
        return fallback, ["模型没有返回舞台，已回落到确定性舞台"]

    boundary = _text(item.get("boundary"))
    if boundary and not _drop_chapter_promise(boundary):
        problems.append("舞台边界写了章号承诺，已丢弃（边界只能写物理/规则约束）")
        boundary = ""
    exit_condition = _text(item.get("exit_condition"))
    if exit_condition and not _drop_chapter_promise(exit_condition):
        problems.append("出口条件写了章号承诺，已丢弃（出口条件只能写可判定的状态）")
        exit_condition = ""

    forces: list[SandboxForce] = []
    for index, entry in enumerate(item.get("active_forces") or []):
        if not isinstance(entry, dict):
            continue
        force = SandboxForce(
            force_id=_text(entry.get("force_id") or entry.get("id") or f"force_{index + 1}", 64),
            name=_text(entry.get("name"), 40),
            want=_text(entry.get("want"), 300),
            behavior=_text(entry.get("behavior"), 400),
            weakness=_text(entry.get("weakness"), 300),
            antagonist_ref=_text(entry.get("antagonist_ref"), 64),
        )
        if force.force_id and force.want:
            forces.append(force)
        else:
            problems.append(f"在场势力 #{index + 1} 缺 id 或欲望，已丢弃")

    clocks: list[SandboxClock] = []
    for index, entry in enumerate(item.get("clocks") or []):
        if not isinstance(entry, dict):
            continue
        on_expire = _text(entry.get("on_expire"), 400)
        if on_expire and not _drop_chapter_promise(on_expire):
            problems.append(f"时钟 #{index + 1} 的到期结果写了章号承诺，已丢弃")
            on_expire = ""
        clock = SandboxClock(
            clock_id=_text(entry.get("clock_id") or f"clk_{index + 1}", 64),
            name=_text(entry.get("name"), 40),
            kind="progress" if str(entry.get("kind")) == "progress" else "countdown",
            total_steps=max(1, min(20, int(entry.get("total_steps") or 4))),
            step=0,
            visible_signal=_text(entry.get("visible_signal"), 200),
            on_expire=on_expire,
            ticks_on=[_text(v, 40) for v in (entry.get("ticks_on") or []) if _text(v, 40)],
            tick_amount=max(1, min(5, int(entry.get("tick_amount") or 1))),
        )
        if clock.ticks_on:
            clocks.append(clock)
        else:
            problems.append(f"时钟 #{index + 1} 没写「什么行为推进它」，已丢弃（不动的钟是装饰）")

    clues: list[SandboxClue] = []
    for index, entry in enumerate(item.get("clue_pool") or []):
        if not isinstance(entry, dict):
            continue
        surface = _text(entry.get("surface"), 300)
        if surface and _CHAPTER_PROMISE.search(surface):
            problems.append(f"线索 #{index + 1} 写了章号承诺，已丢弃")
            continue
        clue = SandboxClue(
            clue_id=_text(entry.get("clue_id") or f"clue_{index + 1}", 64),
            surface=surface,
            reveals=_text(entry.get("reveals"), 300),
            discoverable_by=[
                _text(v, 40) for v in (entry.get("discoverable_by") or []) if _text(v, 40)
            ],
        )
        if clue.surface and clue.discoverable_by:
            clues.append(clue)
        else:
            problems.append(f"线索 #{index + 1} 缺可见形态或发现方式，已丢弃")

    triggers: list[SandboxTrigger] = []
    for index, entry in enumerate(item.get("triggers") or []):
        if not isinstance(entry, dict):
            continue
        conditions: list[TriggerCondition] = []
        for cond in entry.get("when") or []:
            if not isinstance(cond, dict):
                continue
            try:
                conditions.append(TriggerCondition.model_validate(cond))
            except Exception:  # noqa: BLE001
                problems.append(f"触发器 #{index + 1} 的条件不合法，已跳过该条件")
        trigger = SandboxTrigger(
            trigger_id=_text(entry.get("trigger_id") or f"trg_{index + 1}", 64),
            name=_text(entry.get("name"), 60),
            when=conditions,
            then=_text(entry.get("then"), 400),
            once=bool(entry.get("once", True)),
        )
        if trigger.when and trigger.then:
            triggers.append(trigger)
        else:
            problems.append(f"触发器 #{index + 1} 缺条件或结果，已丢弃")

    if not boundary:
        problems.append("舞台没有可判定的边界：这一关拦不住跑飞，需要作者补一条")
    if not exit_condition:
        problems.append("舞台没有可判定的出口条件：作者需要手动决定何时换舞台")

    sandbox = Sandbox(
        name=_text(item.get("name"), 40) or (fallback.name if fallback else "当前舞台"),
        boundary=boundary,
        exit_condition=exit_condition,
        status="active",
        active_forces=forces or (fallback.active_forces if fallback else []),
        clocks=clocks or (fallback.clocks if fallback else []),
        clue_pool=clues,
        triggers=triggers,
    )
    return sandbox, problems


async def design_sandbox(
    session: AsyncSession | None,
    *,
    project_id: str,
    kernel: dict[str, Any],
    genesis: dict[str, Any],
    bible: dict[str, Any],
    contract: dict[str, Any] | None = None,
    architecture: dict[str, Any] | None = None,
    pressure_canon: dict[str, Any] | None = None,
    previous_sandbox: Sandbox | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """生成一个舞台草案。**不落库**：作者看过、确认过才进 `sandboxes`。"""
    fallback = _fallback_sandbox(
        kernel=kernel, bible=bible, pressure_canon=pressure_canon
    )
    response: GatewayResponse | None = None
    try:
        response = await model_gateway.chat_completion(
            node="sandbox",
            task_name="设计互动舞台 (Sandbox)",
            messages=[
                {"role": "system", "content": SANDBOX_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": _user_prompt(
                        kernel=kernel,
                        genesis=genesis,
                        bible=bible,
                        contract=contract,
                        architecture=architecture,
                        previous_sandbox=previous_sandbox,
                    ),
                },
            ],
            session=session,
            user_id=user_id,
            prompt_template="sandbox_design",
            prompt_version="v1",
            temperature=0.7,
            max_tokens=6144,
            response_format={"type": "json_object"},
            # 真实模型失败就抛错；确定性舞台只留给 fake provider 测试替身。
            fallback_fn=(
                (lambda: fallback.model_dump(mode="json"))
                if model_config_manager.get_config().provider == "fake"
                else None
            ),
        )
    except Exception as exc:  # noqa: BLE001
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(f"舞台设计失败：{exc}，请重试") from exc
        logger.warning("sandbox: 模型调用失败，回落确定性舞台：%s", exc)
        response = None

    raw: Any = (response.parsed_json if response and response.parsed_json else None) or {}
    if not raw and model_config_manager.get_config().provider != "fake":
        # 空输出不能落进 normalize_sandbox 的 fallback 分支：那会拿确定性舞台
        # 顶上，作者以为这是模型为本书设计的局。
        raise HardValidationFailed("舞台设计没有返回可用 JSON，请重试")
    sandbox, problems = normalize_sandbox(raw, fallback=fallback)
    if not sandbox.boundary and not sandbox.exit_condition:
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed("模型没有给出可用的舞台（缺边界与出口条件），请重试")
        sandbox = fallback
        problems = ["模型没有给出可用的舞台，已回落到确定性舞台"]
    sandbox.project_id = project_id
    return {
        "sandbox": sandbox,
        "source": "model" if response is not None and response.provider != "fake" else "fallback",
        "problems": problems,
    }


__all__ = [
    "SANDBOX_SYSTEM_PROMPT",
    "design_sandbox",
    "normalize_sandbox",
]
