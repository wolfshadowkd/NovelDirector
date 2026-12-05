import { useEffect, useState } from "react";
import { api } from "../api";
import type { OpeningConditionsView } from "../types";
import { OpeningConditionsCard } from "./OpeningConditionsCard";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 成书后的「开局条件」页：这本书按哪一刻冻结了 Genesis。
 *
 * 这里读的是**已落库**的那一份（`projects.opening_conditions`），不是第 5 步的
 * 草案——两者内容相同，含义不同：草案可以改锚点重新生成，落库的这份是作者
 * 建书时确认的，Genesis 就是按它冻结的。
 *
 * 只读：开局一旦冻进 Genesis 就改不了（要换开局只能开新书）。所以这里不提供
 * 「换一个」按钮——给了按钮却点不动，比没有按钮更让人困惑。
 *
 * 三种状态必须分开显示：
 * 1. `document === null` —— 没做过这一阶段（老项目 / 直接建的书）；
 * 2. `document !== null && !anchor_confirmed` —— 生成了文档但锚点没确认
 *    （正常流程进不到，建书时 `enforce_anchor_confirmed` 会拦住）；
 * 3. 正常：显示锚点与那一刻的初始条件，并说明 Genesis 已按它冻结。
 */
export function OpeningPanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [view, setView] = useState<OpeningConditionsView | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    api
      .getOpeningConditions(projectId)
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

  if (loading && !view) return <Spinner label="读取开局条件…" />;
  if (error) return <Empty>{error}</Empty>;
  if (!view) return null;

  const document = view.document;

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="开局条件"
        subtitle="这本书从哪一刻开始。Genesis 按它冻结，之后改不了。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <Badge tone={view.anchor_confirmed ? "good" : "neutral"}>
              {view.anchor_confirmed ? "锚点已确认" : "锚点未确认"}
            </Badge>
            {view.unresolved_count > 0 && (
              <Badge tone="warn">{view.unresolved_count} 项待确认</Badge>
            )}
          </div>
        }
      >
        {document === null ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这本书没有开局条件记录：要么是建书时还没有这一列（早期项目，补不回来），
            要么是直接建的书。Genesis 仍然存在，只是当时的时间起点没有单独记下来。
          </div>
        ) : !view.anchor_confirmed ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这份文档有时间锚点（{view.anchor ?? "未给出"}），但作者没有确认过。
            正常流程进不到这里——建书时会拦住未确认的锚点。
          </div>
        ) : (
          <>
            <div
              className="muted small"
              style={{ lineHeight: 1.7, marginBottom: 12, color: "var(--good)" }}
            >
              Genesis 已按「{view.anchor}」冻结：下面是那一刻已成立的条件，
              以及当时**尚未发生**的事（它们之后仍然可以正常发生）。
            </div>
            <OpeningConditionsCard document={document} />
          </>
        )}
      </Card>
    </div>
  );
}
