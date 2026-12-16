"""契约文档的读写：一份 JSONB，两个读者（作者 / 建书）。

为什么不复用 `contract_service`：那一层管的是**条款**（clause）——每条必须绑一个
判定器键，闸门靠它拦人。契约文档是另一件事：它描述「这本书后续必须怎么写」，
按八类约束组织，每条带 `level` / `source_reference` / `override_policy`，
大多数规则机器判不了。

两者各占一张表（`contract_documents` / `contract_clauses`），共用 `projects.contract_version`：
改规则两边一起改，确认时一起升版，谁也离不开谁，但谁也不冒充谁。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_one
from app.schemas.contract_document import ContractDocument, ContractDocumentView
from app.schemas.contract_v2 import StyleAndToneGuard
from app.services.arch_v2 import contract_constitution as constitution


def document_hash(document: dict[str, Any] | ContractDocument) -> str:
    """文档指纹：确认记录里存它，事后能回答「这份快照对应哪一版正文」。

    用规范化 JSON（sort_keys + 紧凑分隔符）再哈希，键顺序变了不算改内容。
    """
    payload = (
        document.model_dump(mode="json")
        if isinstance(document, ContractDocument)
        else document
    )
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_document(raw: Any) -> tuple[ContractDocument, list[dict[str, str]]]:
    """规整 + 校验。返回 `(document, problems)`，**不抛错**。

    与 Kernel / Bible 同一条纪律：保存时不拦人，问题交回去。
    模型层只兜「规整之后还不合法」的情况（正常不会发生）。
    """
    normalized, problems = constitution.normalize_contract(
        raw if isinstance(raw, dict) else {}
    )
    # 文风护栏不合法时不让整份文档校验炸掉（那会把作者已经确认的规则也一起丢掉）：
    # 维度原样保留，问题进 problems，确认闸门（`enforce_compiled`）会拦住它。
    guard = normalized.get("style_and_tone_guard")
    if guard is not None:
        try:
            normalized["style_and_tone_guard"] = StyleAndToneGuard.model_validate(guard)
        except Exception as exc:  # noqa: BLE001
            problems = [
                *(problems or []),
                f"style_and_tone_guard 不合法：{exc}",
            ]
            normalized.pop("style_and_tone_guard", None)
    document = ContractDocument.model_validate(normalized)
    # `problems` 是作者要看的文字，`ContractProblem` 是接口的形状。
    return document, [
        {"rule_id": "", "issue": problem} if isinstance(problem, str) else problem
        for problem in problems
    ]


async def write_contract_document(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any] | ContractDocument,
) -> dict[str, Any]:
    """把契约文档写进 `contract_documents`。**调用方负责事务边界**。

    不自己开事务：建书时它要和内核、条款、章节、Genesis 在同一个事务里落，
    嵌套 `transaction()` 会提前 COMMIT 出半截状态。

    版本号也由调用方管：契约文档与条款共用 `projects.contract_version`，
    升版发生在 `contract_service.confirm_contract()` 里。这里再 +1 就会出现
    「条款第 1 版、文档第 2 版」这种对不上的记录。
    """
    from sqlalchemy import text

    model = document if isinstance(document, ContractDocument) else validate_document(document)[0]
    payload = model.model_dump(mode="json")
    version_row = await fetch_one(
        session, "SELECT contract_version FROM projects WHERE id = :pid", pid=project_id
    )
    if version_row is None:
        raise NotFound("project not found", details={"project_id": project_id})
    version = int(version_row.get("contract_version") or 0)
    await session.execute(
        text(
            """
            INSERT INTO contract_documents
                (project_id, contract_version, document, content_hash, updated_at)
            VALUES
                (:pid, :ver, CAST(:doc AS jsonb), :hash, now())
            ON CONFLICT (project_id, contract_version) DO UPDATE
               SET document = EXCLUDED.document,
                   content_hash = EXCLUDED.content_hash,
                   updated_at = now()
            """
        ),
        {
            "pid": project_id,
            "ver": version,
            "doc": json.dumps(payload, ensure_ascii=False),
            "hash": document_hash(payload),
        },
    )
    return {"document": payload, "hash": document_hash(payload)}


async def write_raw_contract_document(
    session: AsyncSession,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """写入未通过 `ContractDocument` 校验的历史形状（StoryContractV2）。

    不丢原文：老版本契约（`contract_version: "2.0"` / `timeline_guards` 形状）
    仍然要给作者看、给下游读，只是校验器不认识它。存进同一张表，读侧按形状分支。
    """
    from sqlalchemy import text

    version_row = await fetch_one(
        session, "SELECT contract_version FROM projects WHERE id = :pid", pid=project_id
    )
    if version_row is None:
        raise NotFound("project not found", details={"project_id": project_id})
    version = int(version_row.get("contract_version") or 0)
    await session.execute(
        text(
            """
            INSERT INTO contract_documents
                (project_id, contract_version, document, content_hash, seed, updated_at)
            VALUES
                (:pid, :ver, CAST(:doc AS jsonb), :hash, TRUE, now())
            ON CONFLICT (project_id, contract_version) DO UPDATE
               SET document = EXCLUDED.document,
                   content_hash = EXCLUDED.content_hash,
                   seed = TRUE,
                   updated_at = now()
            """
        ),
        {
            "pid": project_id,
            "ver": version,
            "doc": json.dumps(payload, ensure_ascii=False),
            "hash": document_hash(payload),
        },
    )
    return {"document": payload, "hash": document_hash(payload)}


#: 结构契约 v2 的护栏字段。任一存在就说明这不是 Baseline Contract v0——
#: 但 `style_and_tone_guard` 除外：现行八类约束文档也带它（项目级文风护栏），
#: 不能单凭这一项把八类文档误判成 v2（会把规则数读成 0、把作者确认的规则藏掉）。
_STRUCTURAL_GUARD_KEYS = (
    "timeline_guards",
    "secrecy_guards",
    "character_voice_guards",
    "structural_obligations",
)


def is_structural_contract(raw: Any) -> bool:
    """这份文档是不是结构契约 v2（StoryContractV2）形状。

    判形状不能靠 `ContractDocument.model_validate` 抛不抛错：那个模型的字段
    全有默认值，v2 文档会被它“校验通过”成空契约。
    """
    if not isinstance(raw, dict):
        return False
    if str(raw.get("contract_version") or "").strip().lower() == "2.0":
        return True
    if str(raw.get("contract_stage") or "").strip():
        return True
    return any(key in raw for key in _STRUCTURAL_GUARD_KEYS)


def is_contract_document(raw: Any) -> bool:
    """这份 payload 是不是一份**已编译好的契约文档**（任一形状）。

    `finalize` 靠它判断「第 5 步编译并确认的那份能不能直接落库」：能，就不该
    再跑一遍模型——重跑既慢（一次编译近两分钟），又可能编出一份与作者确认的
    内容不同的契约，变成「页面 A、库里 B」。

    认两种形状：
    - 旧 StoryContractV2（`contract_version: "2.0"` / `timeline_guards` 等护栏字段）；
    - 现行八类约束文档（`narrative_constraints` 里至少有一条规则）。
      现行文档的 `contract_version` 是 `"1.0"`，**不能**用版本号判形状。
    """
    if is_structural_contract(raw):
        return True
    if not isinstance(raw, dict):
        return False
    constraints = raw.get("narrative_constraints")
    if not isinstance(constraints, dict):
        return False
    return any(isinstance(entries, list) and entries for entries in constraints.values())


def _structural_rule_count(raw: Any) -> int:
    if not isinstance(raw, dict):
        return 0
    return sum(
        len(raw.get(key) or [])
        for key in ("timeline_guards", "secrecy_guards", "character_voice_guards")
    )


async def get_contract_document(
    session: AsyncSession, project_id: str
) -> ContractDocumentView:
    """读这本书当前的契约文档。

    `document=None` 有两种意思，调用方要能分清：
    - 立项期（还没建书）：契约在草稿里，库里本来就没有；
    - 老项目：建书时还没有这张表，读不到。
    `version` 能帮忙区分：0 表示从没确认过契约。
    """
    row = await fetch_one(
        session,
        """
        SELECT d.document AS document, p.contract_version AS version
          FROM projects p
          LEFT JOIN contract_documents d
            ON d.project_id = p.id AND d.contract_version = p.contract_version
         WHERE p.id = :pid
        """,
        pid=project_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    raw = row.get("document")
    version = int(row.get("version") or 0)
    if not raw:
        return ContractDocumentView(document=None, version=version, confirmed=False, rule_count=0)

    # 先认形状再校验。`ContractDocument` 的所有字段都有默认值，结构契约 v2
    # 也能被它「成功」校验成一份空契约（rules=[]）——结构护栏全部丢掉，页面
    # 于是把一整份 v2 契约显示成「库被手改过」。v2 文档必须原样透传。
    if is_structural_contract(raw):
        return ContractDocumentView(
            document=raw,
            version=version,
            confirmed=version > 0,
            rule_count=_structural_rule_count(raw),
        )

    document = ContractDocument.model_validate(raw)
    return ContractDocumentView(
        document=document,
        version=version,
        confirmed=version > 0,
        rule_count=len(document.all_rules()),
    )


async def repair_style_guard(
    session: AsyncSession, project_id: str
) -> ContractDocumentView:
    """给已落库的契约补上缺失的文风护栏（从已确认内核的叙事基调派生）。

    为什么需要这条修复路径：2026-12-15 之前编译的契约（修复前 `normalize_contract`
    不保留、提示词也不要求 `style_and_tone_guard`）整块缺失护栏。契约页按新规则
    把它标成「文风护栏缺失」，而页面上没有重新编译的入口——作者只能看着红条。

    只补 `style_and_tone_guard` 这一块，**不动任何一条规则**：已确认的规则是
    章节闸门的尺子，重排一次会改变整本书的判定；缺的只是「这本书该写成什么样」。
    派生来源与运行时 `style_context` 的兜底同源（已确认内核
    `story_identity.narrative_tone`），并如实写进 provenance。

    幂等：护栏已齐备时原样返回，不写库。内核没有叙事基调时拒绝派生——那会
    退回一句空泛的默认话，等于假数据。
    """
    from app.services import kernel as kernel_service

    row = await fetch_one(
        session,
        """
        SELECT d.document AS document, p.contract_version AS version
          FROM projects p
          LEFT JOIN contract_documents d
            ON d.project_id = p.id AND d.contract_version = p.contract_version
         WHERE p.id = :pid
        """,
        pid=project_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    raw = row.get("document")
    if not isinstance(raw, dict) or not raw:
        raise HardValidationFailed(
            "这本书还没有落库的契约文档，没有可补齐的文风护栏。"
            "请先完成契约编译与确认。",
            details={"project_id": project_id},
        )
    if is_structural_contract(raw):
        raise HardValidationFailed(
            "历史结构契约 v2 不适用文风护栏补齐，请保留原样。",
            details={"project_id": project_id},
        )
    if not constitution.contract_style_guard_problems(raw):
        return await get_contract_document(session, project_id)

    kernel_view = await kernel_service.current_kernel(session, project_id)
    kernel = kernel_view.get("confirmed") or kernel_view.get("kernel") or {}
    identity = kernel.get("story_identity") if isinstance(kernel, dict) else None
    identity = identity if isinstance(identity, dict) else {}
    tones = identity.get("narrative_tone")
    tone_list = (
        [str(t).strip() for t in tones if str(t).strip()]
        if isinstance(tones, list)
        else [str(tones).strip()] if str(tones or "").strip() else []
    )
    if not tone_list:
        raise HardValidationFailed(
            "已确认的故事内核里没有叙事基调（story_identity.narrative_tone），"
            "无法派生文风护栏。请回立项向导「创作契约」重新编译。",
            details={"project_id": project_id},
        )

    patched = {**raw, "style_and_tone_guard": constitution.guard_from_kernel(kernel)}
    # 用 ContractDocument 直接校验并写回：跳过 normalize_contract 的再次规整，
    # 避免已确认的规则被重新投影（只允许新增护栏这一块）。
    document = ContractDocument.model_validate(patched)
    await write_contract_document(session, project_id, document)
    return await get_contract_document(session, project_id)


def enforce_compiled(document: ContractDocument) -> None:
    """建书前的最后一道关：没有规则的契约不该被当成「已确认」。

    空契约写进库，作者会以为这一步做过了；而它既拦不住任何东西，
    也没有给后续章节任何方向。
    """
    if not document.all_rules():
        raise HardValidationFailed(
            "这份契约一条规则都没有，不能作为已确认的契约落库。"
            "请回第 4 步重新编译，或确认是否漏了内核/设定。",
            details={"label": "叙事契约"},
        )
    # 文风护栏是整本书的宪法：缺失 / 缺 tone_rules 的契约不能确认。
    # 以前这里不查，一份没有 style_and_tone_guard 的文档照样落库，
    # 运行时 style_context 只打一条 WARNING 就放行了。
    guard = getattr(document, "style_and_tone_guard", None)
    if not guard or not (guard.tone_rules if hasattr(guard, "tone_rules") else []):
        raise HardValidationFailed(
            "这份契约缺少文风护栏（style_and_tone_guard.tone_rules），不能作为已确认的契约落库。"
            "请回第 5 步重新编译契约。",
            details={"label": "叙事契约", "missing": "style_and_tone_guard.tone_rules"},
        )
