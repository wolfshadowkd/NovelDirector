import { useEffect, useState } from "react";
import { api } from "../api";
import type { ContractDocumentView } from "../types";
import { ContractCard } from "./ContractCard";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 成书后的「叙事契约」页。
 *
 * 这里读的是**已落库**的那一份（`world_bibles.contract`），不是第 4 步的
 * 编译草案——两者内容相同，但含义不同：草案可以重编译，落库的这份是作者
 * 在建书时确认过的、章节闸门依据的那一版。
 *
 * 三种状态必须分开显示，不能都画成一个空页面：
 *
 * 1. `document === null && version === 0` —— 立项期/从没确认过契约。
 * 2. `document === null && version > 0` —— 老项目：建书时还没有这一列。
 *    这不是「契约里没有规则」，是「当时没记下来」，补不回来。
 * 3. `document !== null && rules.length === 0` —— 理论上进不来
 *    （`enforce_compiled` 拦住了空契约），真出现了说明库被手改过。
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

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="叙事契约"
        subtitle="建书时确认的 Baseline Contract v0。每章的闸门按它判——不是建议，是尺子。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <Badge tone={view.confirmed ? "good" : "neutral"}>
              {view.confirmed ? `已确认 · v${view.version}` : "未确认"}
            </Badge>
            <Badge tone="neutral">{view.rule_count} 条规则</Badge>
          </div>
        }
      >
        {document === null ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            {view.version === 0 ? (
              <>
                这本书还没有确认过契约。契约在立项向导第 4 步编译并随建书落库；
                没有它就是「没做」，不是「空的」。
              </>
            ) : (
              <>
                这本书是早期建的：当时还没有契约文档这一列，所以库里没留下内容，
                事后也补不回来（重编译会得到另一份，不是作者当初确认的那份）。
                下方条款仍在闸门里生效。
              </>
            )}
          </div>
        ) : document.rules.length === 0 ? (
          <div className="muted small">
            契约文档在，但一条规则都没有——正常流程进不到这里（建书时会拦住空契约）。
            若确实看到这段，说明库里的内容被改过，建议重新编译后重建契约。
          </div>
        ) : (
          <ContractCard contract={document} />
        )}
      </Card>
    </div>
  );
}
