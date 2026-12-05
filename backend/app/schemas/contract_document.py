"""Baseline Contract v0 的数据结构（Stage 4 方案 §5 的 JSON Schema）。

这里是**唯一**的字段定义：提示词里的 JSON Schema、`normalize_contract()` 的产物、
接口返回体、前端 `types.ts` 里的 `ContractDocument` 全部对齐这一份。

为什么要有显式模型，而不是继续用 `dict[str, Any]`：

- 契约是**跨阶段**的制品（编译 → 作者确认 → 建书落库 → 闸门/评审读取）。
  用 dict 传，字段名写错只有在下游渲染时才炸，而且看起来像「没有契约」。
- 提示词已经把 Schema 写死了，模型只是它的实现。两边各写一份字段表，
  迟早出现「提示词要求 condition、代码里叫 cond」这种分家。
- 枚举值必须收敛。模型很爱写 `blocking` 当 rule_type、`approved` 当 status；
  规整阶段已经降级过一轮，模型层再兜一次，坏值进不了库。

注意 `normalize_contract()` 仍然是**宽松**的：它负责把模型的近似输出收成合法值，
而这个模型负责「收完之后必须长这样」。两者不是重复，是两道不同的关。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ContractRuleType = Literal["hard", "soft", "conditional", "unknown_guard"]
ContractSeverity = Literal["blocking", "warning", "advisory"]
ContractStatus = Literal["proposed", "confirmed", "rejected"]
ContractSource = Literal["user_input", "ai_inferred", "derived"]
ContractCategory = Literal[
    "story_identity",
    "world_fact",
    "character",
    "narrative",
    "reader_promise",
    "information",
    "unknown",
]
ValidationMethod = Literal["deterministic", "semantic", "manual"]


class ContractValidation(BaseModel):
    """这条规则怎么判。

    `method` 说的是**能不能机器判**，不是重不重要：
    `deterministic` 才可能被闸门拦住，`semantic` 只能让模型判，
    `manual` 得作者自己点头。把 `semantic` 写成 `blocking` 是自欺，
    `normalize_contract` 会把它降成 `warning`。
    """

    method: ValidationMethod = "semantic"
    criterion: str = ""


class ContractRule(BaseModel):
    """一条可执行约束。字段与提示词 §5 的 rules[] 一一对应。"""

    rule_id: str = Field(default="", max_length=64)
    category: ContractCategory = "narrative"
    rule_type: ContractRuleType = "soft"
    severity: ContractSeverity = "warning"
    statement: str = ""
    #: 适用范围（全书 / 第一卷 / 某个角色）。空串按「全书」读。
    scope: str = ""
    #: 条件约束的生效条件；无条件时为 null——**不要**写成空串，
    #: 空串会让「有没有条件」这件事变得看不出来。
    condition: str | None = None
    #: 来源字段路径（`kernel.story_premise` / `bible.ability_systems`）。
    #: 没有来源的约束就是凭空造的，`contract_problems()` 会报出来。
    source_refs: list[str] = Field(default_factory=list)
    status: ContractStatus = "proposed"
    source: ContractSource = "ai_inferred"
    validation: ContractValidation = Field(default_factory=ContractValidation)


class ContractUnresolved(BaseModel):
    """暂时不敢写死的约束。

    留在这里比编一条「看起来确定」的规则诚实：作者知道这块还没定，
    而不是被一条假规则挡住。
    """

    topic: str = ""
    reason: str = ""
    impact: str = ""


class ContractChangePolicy(BaseModel):
    """改规则的约定。三句话回答「改了以后怎么办」。"""

    confirmed_rule_change: str = ""
    proposed_rule_handling: str = ""
    unknown_fact_handling: str = ""


class ContractDocument(BaseModel):
    """Baseline Contract v0 整份文档。

    顶层必须是对象（不是规则数组）——提示词 §8 专门为此写了一段，
    因为本地模型在长提示下会退化成 `[{...}]`。
    """

    contract_version: str = "0.1"
    contract_type: str = "baseline"
    #: 这次编译覆盖了什么。结构由编译方决定，这里只要求是对象。
    compilation_scope: dict[str, Any] = Field(default_factory=dict)
    rules: list[ContractRule] = Field(default_factory=list)
    unresolved_constraints: list[ContractUnresolved] = Field(default_factory=list)
    change_policy: ContractChangePolicy = Field(default_factory=ContractChangePolicy)


class ContractProblem(BaseModel):
    """确定性自检发现的问题。不阻断，但作者要知道。"""

    rule_id: str = ""
    issue: str = ""


class ContractCompileResponse(BaseModel):
    """`POST /contract/baseline` 的返回体。

    `source=fallback` 表示模型没给出可用结果（或 provider=fake），
    这时 `document.rules` 是空的——前端必须能区分「没编译」和「编译出空契约」。
    """

    contract: ContractDocument
    source: Literal["model", "fallback"] = "model"
    problems: list[ContractProblem] = Field(default_factory=list)


class ContractDocumentView(BaseModel):
    """`GET /contract/document` 的返回体。

    `version=0` 表示这本书还没有确认过契约；`document` 为 null 表示
    立项期还没编译（契约存在草稿里，建书时才落库）。

    `document` 故意是 `Any` 而不是 `ContractDocument`：`contract_documents`
    里存着两种形状——Baseline Contract v0（`rules`）与结构契约 v2
    （`timeline_guards` / `structural_obligations`）。用 `ContractDocument`
    校验 v2 会“成功”（字段全有默认值）却把结构护栏全部丢掉，读出来就成了
    一份空契约。Baseline 形状仍由 `contract_document.validate_document()`
    在写入/读取路径上校验，这里只负责原样透传。
    """

    document: Any | None = None
    version: int = 0
    confirmed: bool = False
    rule_count: int = 0
