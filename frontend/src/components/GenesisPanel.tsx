import { useEffect, useState } from "react";
import { api } from "../api";
import type { GenesisView, OpeningConditionsView } from "../types";
import { GenesisCard } from "./GenesisCard";
import { OpeningConditionsCard } from "./OpeningConditionsCard";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 成书后的「初始状态」页：这本书的 Genesis 是什么样。
 *
 * 读的是**已落库**的那一份（`projects.genesis`），不是第 6 步的草案——两者
 * 内容相同，含义不同：草案可以重生成，落库的这份是作者确认过的，所有 Canon
 * Delta 都以它为基准。
 *
 * 「开局条件」不再单独一栏：它回答「从哪一刻开始」，Genesis 回答「那一刻是
 * 什么样」，两者本来就是同一件事的两面。折叠在页尾只读展示，既不会让作者把
 * 「未来才会发生的事」读成初始状态，也不用为了看一眼锚点再切一栏。
 *
 * 只读：Genesis 一旦冻结就改不了（要改只能开修订版本并重放）。所以这里不提供
 * 「重新生成」按钮——给了按钮却点不动，比没有按钮更让人困惑。
 *
 * 三种状态必须分开显示：
 * 1. `document === null` —— 没走过这一阶段（老项目 / 直接建的书）；
 * 2. `document !== null && !confirmed` —— 有草案但没确认（正常流程进不到，
 *    建书时 `enforce_confirmed` 会拦住）；
 * 3. 正常：显示那一刻的初始状态，并说明它是后续所有状态的基准。
 */
export function GenesisPanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [view, setView] = useState<GenesisView | null>(null);
  const [opening, setOpening] = useState<OpeningConditionsView | null>(null);
  const [characters, setCharacters] = useState<Array<{ id?: string; character_id?: string; name: string }>>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      api.getGenesis(projectId),
      api.getBible(projectId).catch(() => null),
      api.getState(projectId).catch(() => null),
      api.getOpeningConditions(projectId).catch(() => null),
    ])
      .then(([data, bibleData, stateData, openingData]) => {
        if (cancelled) return;
        setView(data);
        setOpening(openingData);
        const chars: Array<{ id?: string; character_id?: string; name: string }> = [];
        if (stateData && Array.isArray(stateData.characters)) {
          chars.push(...stateData.characters);
        }
        if (bibleData) {
          const b = bibleData as Record<string, unknown>;
          const bChars =
            (b.characters as Array<{ id?: string; character_id?: string; name: string }>) ||
            ((b.current as Record<string, unknown>)?.document as Record<string, unknown>)?.characters ||
            ((b.confirmed as Record<string, unknown>)?.document as Record<string, unknown>)?.characters ||
            [];
          if (Array.isArray(bChars)) {
            chars.push(...bChars);
          }
        }
        setCharacters(chars);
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

  if (loading && !view) return <Spinner label="读取初始状态…" />;
  if (error) return <Empty>{error}</Empty>;
  if (!view) return null;

  const document = view.document;

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="初始世界状态（Genesis）"
        subtitle="故事开始那一刻的客观状态。之后所有状态都是「Genesis + 已提交的 Delta」。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <Badge tone={view.confirmed ? "good" : "neutral"}>
              {view.confirmed ? "已冻结" : "未确认"}
            </Badge>
            {view.uninitialized_domains.length > 0 && (
              <Badge tone="warn">{view.uninitialized_domains.length} 域未初始化</Badge>
            )}
            {view.unresolved_count > 0 && <Badge tone="warn">{view.unresolved_count} 项未决</Badge>}
          </div>
        }
      >
        {document === null ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这本书没有 Genesis 记录：要么是建书时还没有这一列（早期项目，补不回来），
            要么是直接建的书。运行时的初始快照仍然存在，只是当时那一刻的状态没有
            单独写成文档。
          </div>
        ) : !view.confirmed ? (
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这份初始状态还没有被作者确认。正常流程进不到这里——建书时会拦住未确认的
            Genesis。
          </div>
        ) : (
          <>
            <div
              className="muted small"
              style={{ lineHeight: 1.7, marginBottom: 12, color: "var(--good)" }}
            >
              Genesis 已冻结：下面是故事开始那一刻的客观状态。之后每一章的变化都以它
              为基准，不再回头修改。
            </div>
            <GenesisCard document={document} problems={view.problems} characters={characters} />
          </>
        )}
      </Card>

      {opening?.document && (
        <details
          style={{
            border: "1px solid var(--line)",
            borderRadius: 8,
            padding: "10px 14px",
            backgroundColor: "var(--panel-2)",
          }}
        >
          <summary style={{ cursor: "pointer", fontSize: 13 }}>
            <b>开局条件（只读）</b>
            <span className="muted small" style={{ marginLeft: 8 }}>
              {opening.anchor ? `开局锚点：${opening.anchor}` : "从哪一刻开始"}
              {opening.anchor_confirmed ? " · 已确认" : " · 未确认"}
            </span>
          </summary>
          <div style={{ marginTop: 12 }}>
            <OpeningConditionsCard document={opening.document} />
          </div>
        </details>
      )}
    </div>
  );
}
