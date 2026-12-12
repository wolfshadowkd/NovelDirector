import { useEffect, useState } from "react";
import { api } from "../api";
import type { ArchitectureView } from "../types";
import { ArchitectureCard } from "./ArchitectureCard";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 成书后的「叙事架构」页：这本书按什么结构走完。
 *
 * 读的是**已落库**的那一份（`projects.narrative_architecture`），不是第 7 步的
 * 草案——两者内容相同，含义不同：草案可以重生成，落库的这份是作者确认过的，
 * 每一章的局面卡与 Core Bible 都以它为据。
 *
 * 只读：确认后不可被草案覆盖（要改只能开修订版本）。所以这里不给「重新生成」
 * 按钮——给了按钮却点不动，比没有按钮更让人困惑。
 *
 * 三种状态必须分开显示：
 * 1. `document === null` —— 没走过这一阶段（老项目 / 直接建的书）；
 * 2. `document !== null && !confirmed` —— 有草案但没确认（正常流程进不到，
 *    建书时 `enforce_confirmed` 会拦住）；
 * 3. 正常：显示结构，并说明它是设计而不是状态。
 */
export function ArchitecturePanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [view, setView] = useState<ArchitectureView | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    api
      .getArchitecture(projectId)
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

  if (loading && !view) return <Spinner label="读取叙事架构…" />;
  if (error) return <Empty>{error}</Empty>;
  if (!view) return null;

  const document = view.document;

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="叙事架构（已确认设计）"
        subtitle="这是你建书时确认的那一版结构设计：故事由哪些线构成、怎么互相推动、最后必须兑现什么。它是设计，不是状态；要改需回到立项阶段重新生成。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <Badge tone={view.confirmed ? "good" : "neutral"}>
              {view.confirmed ? "已确认" : "未确认"}
            </Badge>
            {view.main_threads > 0 && <Badge tone="accent">{view.main_threads} 条主线</Badge>}
            {view.open_decisions > 0 && (
              <Badge tone="warn">{view.open_decisions} 项待你决定</Badge>
            )}
          </div>
        }
      >
        {document === null ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这本书没有叙事架构记录：要么是建书时还没有这一列（早期项目，补不回来），
            要么是直接建的书。已写好的章节不受影响，只是当时那份结构设计没有单独
            存成文档。
          </div>
        ) : !view.confirmed ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这份架构还没有被作者确认。正常流程进不到这里——建书时会拦住未确认的
            架构。
          </div>
        ) : (
          <>
            <div
              className="muted small"
              style={{ lineHeight: 1.7, marginBottom: 12, color: "var(--good)" }}
            >
              架构已确认：下面是这本书的结构。它不进状态库——每章实际发生了什么仍然
              由「Genesis + 已提交的 Delta」决定，这里定的是这些事件必须落在一个
              什么样的结构里。
            </div>
            <ArchitectureCard document={document} problems={view.problems} />
            {view.locked_reason && (
              <div className="muted small" style={{ lineHeight: 1.7, marginTop: 12 }}>
                {view.locked_reason} 因此这一页只读：如果确实要改结构，需先处理已有规划与章节，
                再回立项阶段重新生成。
              </div>
            )}
          </>
        )}
      </Card>
    </div>
  );
}
