"""Story Contract 的数据结构（规格驱动、行为规范版）。

这里是**唯一**的字段定义：提示词里的 JSON Schema、`normalize_contract()` 的产物、
接口返回体、前端 `types.ts` 里的 `ContractDocument` 全部对齐这一份。

## 契约只定义创作规则

契约回答的是「AI 之后怎么写」，不是「故事里有什么」。所以：

- 不存故事事实：人物、世界规则、开局事件的正文属于 Kernel / Bible / Genesis，
  契约只能**引用**它们的字段路径（`source_reference`），由下游去读原文。
- 不存未来剧情：章节路标、钩子类型、伏笔窗口属于 Planning 与章蓝图，契约里
  一条都没有。改档期就该只改规划，不该顺带改契约版本。
- 不把推断当事实：`source: "inferred"` 的规则是模型按已确认资料推出来的，
  只能落到 `principle` / `preference`，并在作者确认前保持 `proposed`。

## level 与闸门强度

作者写 `level`（三档），闸门读 `layer`（四档）。`layer` 由编译器绑定，模型与
作者都填不了：

- `mandatory` → `hard`（拦截）
- `principle` → `structural`（需豁免）
- `preference` → `preference`（只记录）

`inferred` 规则即使声明 `mandatory` 也会被降成 `principle`：AI 推断不能靠一句
「必须」变成硬约束。

## 分类以「约束落在哪个域」划分

`category` 只是展示与分组用的域标签，不再是「规则类型」。旧的
`story_identity / reader_promise / information / unknown` 四类是把上游设定
再抄一遍的借口，已经删除。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.contract_v2 import StyleAndToneGuard

ContractCategory = Literal[
    "identity",
    "character",
    "world_and_canon",
    "causality",
    "creative_authority",
    "narrative_expression",
    "pacing_and_experience",
    "content_and_quality",
]

#: 约束等级：作者可声明。冲突优先级：mandatory > principle > preference。
ContractLevel = Literal["mandatory", "principle", "preference"]

#: 闸门强度：由编译器从 level + source 绑定，不接受模型输入。
ContractLayer = Literal["hard", "structural", "soft", "preference"]

ContractSeverity = Literal["blocking", "warning", "advisory"]
ContractStatus = Literal["proposed", "confirmed", "rejected"]

#: 规则依据来自哪一份上游文档。空串表示没有可追溯依据（会被报为问题）。
ContractSource = Literal["kernel", "genesis", "bible", "inferred", ""]

ValidationMethod = Literal["deterministic", "semantic", "manual"]

#: 八类约束的展示顺序与中文名。前端直接用它分组，不在页面里另写一份。
CONTRACT_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("identity", "叙事身份"),
    ("character", "角色塑造"),
    ("world_and_canon", "世界与事实"),
    ("causality", "因果与剧情"),
    ("creative_authority", "创作权责"),
    ("narrative_expression", "叙事表现"),
    ("pacing_and_experience", "节奏与阅读体验"),
    ("content_and_quality", "内容与质量"),
)

#: level -> 闸门层。inferred 的 mandatory 在 `contract_layer_for` 里再降一档。
LAYER_BY_LEVEL: dict[str, str] = {
    "mandatory": "hard",
    "principle": "structural",
    "preference": "preference",
}


class ContractValidation(BaseModel):
    """这条规则怎么判。

    `method` 说的是**能不能机器判**，不是重不重要：
    `deterministic` 才可能被闸门拦住，`semantic` 只能让模型判，
    `manual` 得作者自己点头。把 `semantic` 写成 `mandatory` 是自欺，
    规整时会被降成 `principle`。
    """

    method: ValidationMethod = "semantic"
    criterion: str = ""


class ContractRule(BaseModel):
    """一条创作约束。字段与提示词输出结构一一对应。"""

    rule_id: str = Field(default="", max_length=64)
    category: ContractCategory = "narrative_expression"
    rule: str = ""
    level: ContractLevel = "principle"
    #: 设置这条约束的原因。作者改契约时要靠它判断「删了会不会出事」。
    rationale: str = ""
    source: ContractSource = ""
    #: 对应的输入内容或设定：`kernel.story_premise` / `opening_conditions.options[].scope` /
    #: `bible.world_rules`。只记路径，不抄正文。
    source_reference: list[str] = Field(default_factory=list)
    #: 允许修改吗、要满足什么条件。AI 推断的规则在这里要写明「需作者确认后
    #: 才能升为 mandatory」，否则它会慢慢变成没人批准过的硬红线。
    override_policy: str = ""
    #: 以下三个由编译器绑定，不来自模型。
    layer: ContractLayer = "soft"
    severity: ContractSeverity = "warning"
    validation: ContractValidation = Field(default_factory=ContractValidation)
    status: ContractStatus = "proposed"


class ContractConflictResolution(BaseModel):
    """冲突怎么处理。

    来自代码里的冲突矩阵（`arch_v2.authority.CONFLICT_MATRIX`），不是模型写的
    自由文本：下一轮生成不该把「人物错误认知不是事实错误」改写成别的话。
    """

    priority_principles: list[str] = Field(default_factory=list)
    exception_rules: list[str] = Field(default_factory=list)
    user_authorization_required: list[str] = Field(default_factory=list)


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
    """Story Contract 整份文档。

    顶层必须是对象（不是规则数组）——本地模型在长提示下会退化成 `[{...}]`。
    """

    contract_version: str = "1.0"
    contract_type: str = "baseline"
    lifecycle_status: Literal["draft", "confirmed"] = "draft"
    contract_purpose: str = ""
    #: 这次编译覆盖了什么。结构由编译方决定，这里只要求是对象。
    compilation_scope: dict[str, Any] = Field(default_factory=dict)
    narrative_constraints: dict[str, list[ContractRule]] = Field(default_factory=dict)
    conflict_resolution: ContractConflictResolution = Field(
        default_factory=ContractConflictResolution
    )
    unresolved_constraints: list[ContractUnresolved] = Field(default_factory=list)
    change_policy: ContractChangePolicy = Field(default_factory=ContractChangePolicy)
    #: 项目级文风护栏（全书宪法）。运行时 `style_context` 从这里读；
    #: 缺失时 `enforce_compiled` 会拦住确认，不再让残缺契约静默放行。
    style_and_tone_guard: StyleAndToneGuard | None = None

    def all_rules(self) -> list[ContractRule]:
        """按八类固定顺序摊平，空分类不出现。"""
        out: list[ContractRule] = []
        for key, _label in CONTRACT_CATEGORIES:
            out.extend(self.narrative_constraints.get(key) or [])
        return out


class ContractDocumentView(BaseModel):
    """`GET /contract/document` 的返回体。

    `version=0` 表示这本书还没有确认过契约；`document` 为 null 表示
    立项期还没编译（契约存在草稿里，建书时才落库）。

    `document` 故意是 `Any` 而不是 `ContractDocument`：`contract_documents`
    里可能残留别的形状（历史契约）。用 `ContractDocument` 校验会把不认识的
    形状“成功”成一份空契约，读出来就成了「库里没有规则」。这里只负责原样
    透传，形状判断交给读侧 `_is_structured_document`。
    """

    document: Any | None = None
    version: int = 0
    confirmed: bool = False
    rule_count: int = 0


class ContractProblem(BaseModel):
    """确定性自检发现的问题。不阻断，但作者要知道。"""

    rule_id: str = ""
    issue: str = ""


class ContractCompileResponse(BaseModel):
    """`POST /contract/baseline` 的返回体。

    `source=fallback` 表示模型没给出可用结果（或 provider=fake），
    这时 `document.narrative_constraints` 是空的——前端必须能区分
    「没编译」和「编译出空契约」。
    """

    contract: ContractDocument
    source: Literal["model", "fallback"] = "model"
    problems: list[ContractProblem] = Field(default_factory=list)
