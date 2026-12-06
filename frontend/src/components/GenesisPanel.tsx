import { useEffect, useState } from "react";
import { api } from "../api";
import type { GenesisView, OpeningConditionsView, TimelineGuard } from "../types";
import { GenesisCard } from "./GenesisCard";
import { Badge, Card, Empty, errorText, Spinner } from "./ui";

/**
 * 成书后的「初始状态」页：这本书的 Genesis 是什么样。
 *
 * 读的是**已落库**的那一份（`projects.genesis`），不是第 6 步的草案——两者
 * 内容相同，含义不同：草案可以重生成，落库的这份是作者确认过的，所有 Canon
 * Delta 都以它为基准。
 *
 * 只读：Genesis 一旦冻结就改不了（要改只能开修订版本并重放）。所以这里不提供
 * 「重新生成」按钮——给了按钮却点不动，比没有按钮更让人困惑。
 *
 * 三种状态必须分开显示：
 * 1. `document === null` —— 没走过这一阶段（老项目 / 直接建的书）；
 * 2. `document !== null && !confirmed` —— 有草案但没确认（正常流程进不到，
 *    建书时 `enforce_confirmed` 会拦住）；
 * 3. 正常：显示那一刻的初始状态，并说明它是后续所有状态的基准。
 *
 * 页尾补一段「开局时刻」：锚点 + 哪些里程碑在开局前已经发生、哪些当时还没发生、
 * 哪些后来被正文写掉了。前两段是冻结的 Genesis 事实，第三段是拿正文时间线现算的
 * ——它只用来告诉作者「这条禁区已经被兑现」，不改变 Genesis 本身。
 */

const MILESTONE_RE = /^\s*([Mm]\d+)\s*[:：]\s*([\s\S]*)$/;

interface MilestoneRow {
  id: string;
  text: string;
  guard_id?: string;
}

/** `"M3：陆鸣…"` → `{id:"M3", text:"陆鸣…"}`；拆不开就把整句当正文。 */
function splitMilestone(raw: string): MilestoneRow {
  const body = String(raw ?? "").trim();
  const match = MILESTONE_RE.exec(body);
  if (!match) return { id: "", text: body };
  return { id: match[1].toUpperCase(), text: match[2].trim() };
}

/** 同一编号重复出现只留一条：旧数据会把 excluded 存两份。 */
function dedupeMilestones(items: unknown): MilestoneRow[] {
  const list = Array.isArray(items) ? items : [];
  const seen = new Set<string>();
  const out: MilestoneRow[] = [];
  for (const item of list) {
    const raw =
      item && typeof item === "object"
        ? String(
            (item as { event?: unknown; value?: unknown }).event ??
              (item as { value?: unknown }).value ??
              "",
          )
        : String(item ?? "");
    const row = splitMilestone(raw);
    if (!row.text) continue;
    const key = row.id || row.text;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(row);
  }
  return out;
}

function genesisEventLists(document: unknown): {
  occurred: unknown;
  excluded: unknown;
} {
  if (!document || typeof document !== "object") return { occurred: [], excluded: [] };
  const doc = document as Record<string, unknown>;
  return {
    occurred: doc.occurred_events ?? [],
    excluded: doc.excluded_events ?? [],
  };
}

/**
 * 开局时刻的里程碑划分：已发生 / 尚未发生 / 后来已兑现。
 *
 * 对齐规则：契约 `timeline_guards` 是按同一份 excluded 列表、同一顺序生成的，
 * 所以第 n 条未发生事件对应 `tg_{n+1}`。正文里出现了该里程碑编号，就算「已兑现」。
 */
const MILESTONE_COLUMN: React.CSSProperties = {
  border: "1px solid var(--line-soft)",
  borderRadius: 6,
  padding: "10px 12px",
  backgroundColor: "var(--panel)",
};

function MilestoneList({ rows, tone }: { rows: MilestoneRow[]; tone: "good" | "warn" | "accent" }) {
  if (rows.length === 0) {
    return <div className="muted small">（无）</div>;
  }
  return (
    <ol style={{ margin: 0, paddingLeft: 0, listStyle: "none", display: "grid", gap: 6 }}>
      {rows.map((row) => (
        <li key={`${row.id || row.text}`} style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
          <Badge tone={tone}>{row.id || "事件"}</Badge>
          <span style={{ fontSize: 13, lineHeight: 1.6 }}>{row.text}</span>
          {row.guard_id && (
            <span className="muted small" style={{ marginLeft: "auto", whiteSpace: "nowrap" }}>
              禁区 {row.guard_id}
            </span>
          )}
        </li>
      ))}
    </ol>
  );
}

const OpeningTimelineCard: React.FC<{
  label: string;
  occurred: MilestoneRow[];
  pending: MilestoneRow[];
  realized: MilestoneRow[];
}> = ({ label, occurred, pending, realized }) => (
  <div style={{ display: "grid", gap: 10 }}>
    <div style={{ fontSize: 13, lineHeight: 1.7 }}>
      <span className="muted">开局时刻边界：</span>
      <b>{label}</b>
    </div>
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
        gap: 10,
      }}
    >
      <div style={MILESTONE_COLUMN}>
        <div style={{ marginBottom: 6, fontSize: 13, fontWeight: 600, color: "var(--good)" }}>
          ✓ 开局前已发生（{occurred.length}）
        </div>
        <MilestoneList rows={occurred} tone="good" />
      </div>
      <div style={MILESTONE_COLUMN}>
        <div style={{ marginBottom: 6, fontSize: 13, fontWeight: 600, color: "var(--bad)" }}>
          ⛔ 开局时尚未发生（{pending.length}）
        </div>
        <MilestoneList rows={pending} tone="warn" />
      </div>
      {realized.length > 0 && (
        <div style={MILESTONE_COLUMN}>
          <div style={{ marginBottom: 6, fontSize: 13, fontWeight: 600, color: "var(--accent)" }}>
            ✅ 后来已在正文兑现（{realized.length}）
          </div>
          <MilestoneList rows={realized} tone="accent" />
        </div>
      )}
    </div>
    <div className="muted small" style={{ lineHeight: 1.7 }}>
      「开局时尚未发生」是时间事实，不是永久禁令：这些事之后可以正常发生，只是不能
      当成开局时就已经知道或已经发生的事实来写。「后来已在正文兑现」按已落库的章节
      时间线判定，不改变 Genesis 本身。
    </div>
  </div>
);

export function GenesisPanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [view, setView] = useState<GenesisView | null>(null);
  /** 开局条件：页尾只读展示作者最终选定的那一个切入点。 */
  const [opening, setOpening] = useState<OpeningConditionsView | null>(null);
  /** 契约里的时间线禁区：按顺序对接 Genesis 的 excluded，用来显示「已兑现」。 */
  const [guards, setGuards] = useState<TimelineGuard[]>([]);
  /** 已落库的章节时间线：正文真正写掉的事件，是「已兑现」的唯一依据。 */
  const [writtenEvents, setWrittenEvents] = useState<string[]>([]);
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
      api.getContractDocument(projectId).catch(() => null),
    ])
      .then(([data, bibleData, stateData, openingData, contractData]) => {
        if (cancelled) return;
        setView(data);
        setOpening(openingData);
        // 契约两种形状：只有结构契约 v2 有 `timeline_guards`，Baseline v0 没有。
        const contractDoc = contractData?.document as
          | { timeline_guards?: TimelineGuard[] }
          | null
          | undefined;
        setGuards(Array.isArray(contractDoc?.timeline_guards) ? contractDoc.timeline_guards : []);
        const timeline = (stateData?.timeline ?? []) as Array<{ summary?: string }>;
        setWrittenEvents(
          timeline.map((event) => String(event.summary ?? "")).filter((text) => text.trim()),
        );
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

  // ---- 开局时刻的里程碑三段划分 ----
  // 已发生 / 未发生取自冻结的 Genesis；「已兑现」按章节时间线现算。
  // 契约按同一份 excluded 列表、同一顺序生成，所以第 n 条未发生事件对应 tg_{n+1}。
  const lists = genesisEventLists(document);
  const occurredRows = dedupeMilestones(lists.occurred);
  const excludedRows = dedupeMilestones(lists.excluded);
  const pendingRows: MilestoneRow[] = [];
  const realizedRows: MilestoneRow[] = [];
  excludedRows.forEach((row, index) => {
    const guard = guards[index];
    const written = writtenEvents.some((summary) => {
      if (!summary.trim()) return false;
      if (row.id) return splitMilestone(summary).id === row.id;
      return !!row.text && summary.includes(row.text);
    });
    const entry = { ...row, guard_id: guard?.guard_id };
    if (written) realizedRows.push(entry);
    else pendingRows.push(entry);
  });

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

      {opening?.anchor && (
        <Card
          title="开局时刻（只读）"
          subtitle="这本书从哪一刻开始、那一刻之前已经发生了什么、之后还有哪些事不能算作已知。"
          actions={
            <Badge tone={opening.anchor_confirmed ? "good" : "warn"}>
              {opening.anchor_confirmed ? "已确认" : "未确认"}
            </Badge>
          }
        >
          <OpeningTimelineCard
            label={opening.anchor}
            occurred={occurredRows}
            pending={pendingRows}
            realized={realizedRows}
          />
        </Card>
      )}
    </div>
  );
}
