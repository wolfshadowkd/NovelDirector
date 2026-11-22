"""契约文档的读写：一份 JSONB，两个读者（作者 / 建书）。

为什么不复用 `contract_service`：那一层管的是**条款**（clause）——每条必须绑一个
判定器键，闸门靠它拦人。契约文档（Contract v0）是另一件事：它描述「这本书必须
遵守什么」，带 `source_refs` 与 `validation.method`，大多数规则机器判不了。

两者共存于 `world_bibles` 同一行、共用 `projects.contract_version`：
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
from app.services import contract_constitution as constitution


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
    return ContractDocument.model_validate(normalized), problems


async def write_contract_document(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any] | ContractDocument,
) -> dict[str, Any]:
    """把契约文档写进圣经行。**调用方负责事务边界**。

    不自己开事务：建书时它要和内核、条款、章节、Genesis 在同一个事务里落，
    嵌套 `transaction()` 会提前 COMMIT 出半截状态。

    版本号也由调用方管：契约文档与条款共用 `projects.contract_version`，
    升版发生在 `contract_service.insert_contract(status=confirmed)` 里。
    这里再 +1 就会出现「条款第 1 版、文档第 2 版」这种对不上的记录。
    """
    model = document if isinstance(document, ContractDocument) else validate_document(document)[0]
    payload = model.model_dump(mode="json")
    row = await fetch_one(
        session,
        """
        UPDATE world_bibles
           SET contract = CAST(:doc AS JSONB), updated_at = now()
         WHERE project_id = :pid
        RETURNING id
        """,
        doc=json.dumps(payload, ensure_ascii=False),
        pid=project_id,
    )
    if not row:
        raise NotFound(
            "world bible not found; the contract document is written when the book is built",
            details={"project_id": project_id},
        )
    return {"document": payload, "hash": document_hash(payload)}


async def get_contract_document(
    session: AsyncSession, project_id: str
) -> ContractDocumentView:
    """读这本书当前的契约文档。

    `document=None` 有两种意思，调用方要能分清：
    - 立项期（还没建书）：契约在草稿里，库里本来就没有；
    - 老项目：建书时还没有这一列，`contract` 是 NULL。
    `version` 能帮忙区分：0 表示从没确认过契约。
    """
    row = await fetch_one(
        session,
        """
        SELECT w.contract AS document, p.contract_version AS version
          FROM projects p
          LEFT JOIN world_bibles w ON w.project_id = p.id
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
    try:
        document = ContractDocument.model_validate(raw)
        return ContractDocumentView(
            document=document,
            version=version,
            confirmed=version > 0,
            rule_count=len(document.rules),
        )
    except Exception:
        # 兼容 StoryContractV2：若不是老 ContractDocument，直接返回 raw 的 View
        rule_cnt = 0
        if isinstance(raw, dict):
            rule_cnt = (
                len(raw.get("timeline_guards") or [])
                + len(raw.get("secrecy_guards") or [])
                + len(raw.get("character_voice_guards") or [])
            )
        return ContractDocumentView(
            document=raw,  # type: ignore[arg-type]
            version=version,
            confirmed=version > 0,
            rule_count=rule_cnt,
        )


def enforce_compiled(document: ContractDocument) -> None:
    """建书前的最后一道关：没有规则的契约不该被当成「已确认」。

    空契约写进库，作者会以为这一步做过了；而它既拦不住任何东西，
    也没有给后续章节任何方向。
    """
    if not document.rules:
        raise HardValidationFailed(
            "这份契约一条规则都没有，不能作为已确认的契约落库。"
            "请回第 4 步重新编译，或确认是否漏了内核/设定。",
            details={"label": "叙事契约"},
        )
