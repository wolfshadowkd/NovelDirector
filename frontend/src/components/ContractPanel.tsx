import { useEffect, useState } from "react";
import { api } from "../api";
import type { ContractDocument, ContractDocumentView } from "../types";
import { ContractCard, isContractV2 } from "./ContractCard";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 成书后的「创作契约」页。
 *
 * 这里读的是**已落库**的那一份（`contract_documents`），不是第 6 步的
 * 编译草案——两者内容相同，但含义不同：草案可以重编译，落库的这份是作者
 * 在建书时确认过的、章节闸门依据的那一版。
 *
 * 三种状态必须分开显示，不能都画成一个空页面：
 *
 * 1. `document === null && version === 0` —— 立项期/从没确认过契约。
 * 2. `document === null && version > 0` —— 有版本但没有文档：内核修订后
 *    契约版本前移、新文档还没重新编译。补不回来也不该假装是空的。
 * 3. `document !== null` —— 已落库。新契约带 `narrative_constraints`；
 *    历史项目可能读到结构契约 v2（`timeline_guards`），那只是只读记录。
 */
export function ContractPanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [view, setView] = useState<ContractDocumentView | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [repairing, setRepairing] = useState(false);
  const [repairError, setRepairError] = useState("");

  const repairGuard = () => {
    setRepairing(true);
    setRepairError("");
    api
      .repairContractGuard(projectId)
      .then((data) => setView(data))
      .catch((err) => setRepairError(errorText(err)))
      .finally(() => setRepairing(false));
  };

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    api
      .getContractDocument(projectId)
      .then((data) => {
        if (!cancelled) setView(data);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, refreshKey]);

  if (loading && !view) return <Spinner label="读取契约…" />;
  if (error) return <Empty>{error}</Empty>;
  if (!view) return null;

  const document = view.document;
  // 两种形状：新契约按八类约束组织，历史结构契约 v2 挂在 `timeline_guards`
  // 等字段上。先判形状再判空，否则一份完整的 v2 契约会被误报成坏数据。
  const legacy = isContractV2(document);
  const guardMissing =
    !legacy &&
    document !== null &&
    (!(document as ContractDocument).style_and_tone_guard ||
      ((document as ContractDocument).style_and_tone_guard?.tone_rules?.length ?? 0) === 0);

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="创作契约"
        subtitle="建书时确认的创作契约。每章的闸门按它判——不是建议，是尺子。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <Badge tone={view.confirmed ? "good" : "neutral"}>
              {view.confirmed ? `已确认 · v${view.version}` : "未确认"}
            </Badge>
            <Badge tone="neutral">
              {legacy
                ? `历史结构契约 ${(document as { contract_version?: string } | null)?.contract_version ?? ""}`
                : `${view.rule_count} 条规则`}
            </Badge>
          </div>
        }
      >
        {document === null ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            {view.version === 0 ? (
              <>
                这本书还没有确认过契约。契约在立项向导「创作契约」编译并随建书落库；
                没有它就是「没做」，不是「空的」。
              </>
            ) : (
              <>
                当前契约版本 v{view.version} 没有对应的契约文档：要么这是早期建的
                书（当时还没有这张表），要么是在「故事内核」里应用修订后契约版本
                前移、新文档还没重新编译。条款仍在闸门里生效；需要文档对应上时，
                重新编译并确认那一版。
              </>
            )}
          </div>
        ) : view.rule_count === 0 ? (
          <div className="muted small">
            契约文档在，但一条规则都没有——正常流程进不到这里（建书时会拦住空契约）。
            若确实看到这段，说明库里的内容被改过，建议重新编译后重建契约。
          </div>
        ) : (
          <>
            {repairError && (
              <div className="check-banner check-warn" style={{ marginBottom: 10 }}>
                <b>补齐文风护栏失败</b>
                <span>{repairError}</span>
              </div>
            )}
            <ContractCard
              contract={document}
              onRepairGuard={guardMissing ? repairGuard : undefined}
              repairing={repairing}
            />
          </>
        )}
      </Card>
    </div>
  );
}
