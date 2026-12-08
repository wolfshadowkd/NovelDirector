import { useEffect, useState } from "react";
import { api } from "../api";
import type {
  CurrentStateView,
  GenesisView,
  OpeningOption,
  OpeningView,
} from "../types";
import { GenesisCard } from "./GenesisCard";
import { Badge, Card, Empty, PANEL_STYLE, errorText, Spinner } from "./ui";

/**
 * 成书后的「实时状态」页。
 *
 * 读的是**快照**，不是 Genesis 文档：
 *
 *   state_snapshots（当前分支）
 *     ├─ state_version=0 / kind='initial'        T=0 开局快照
 *     └─ state_version=N / kind='chapter_finalize' 每章定稿快照
 *
 * 两份载荷同构，都带完整 `RuntimeStateV2`。所以本页顶部只回答一个问题：
 * 「当前分支截至最后一章定稿，世界与叙事推进到哪了」。
 *
 * 开局时刻（T=0 的 Genesis 文档 + 里程碑边界）仍然只读，收在页尾的折叠区里：
 * 它是这本书的来源，不是当前状态。Genesis 一旦冻结就不改；要改只能开新书或
 * 走修订版本。
 *
 * 章节内未定稿的 working state 不并进来：那些变化可能被放弃，混入正典会让
 * 作者看到一个随时回退的数字。
 */

const OpeningCard: React.FC<{ card: OpeningOption }> = ({ card }) => {
  const cast = (card.on_stage ?? []).map((c) =>
    [c.name, c.position, c.condition].filter(Boolean).join(" / "),
  );
  const rows: Array<[string, string]> = [
    ["开局", card.label],
    ["舞台", [card.stage.location, card.stage.era].filter(Boolean).join("（") + (card.stage.era ? "）" : "")],
    ["主角此刻", [card.protagonist.position, card.protagonist.condition].filter(Boolean).join("；")],
    ["手里/身上", (card.protagonist.holding ?? []).join("、")],
    ["已知", (card.protagonist.knows ?? []).join("；")],
    ["此刻在场", cast.join("；")],
    ["正在逼近", card.immediate_pressure],
    ["眼前的冲突", card.first_conflict],
  ];
  return (
    <div style={{ display: "grid", gap: 6 }}>
      {rows
        .filter(([, value]) => value && value.trim())
        .map(([label, value]) => (
          <div key={label} style={{ display: "flex", gap: 10, fontSize: 13, lineHeight: 1.7 }}>
            <span className="muted" style={{ flex: "none", width: 72 }}>
              {label}
            </span>
            <span>{value}</span>
          </div>
        ))}
      <div className="muted small" style={{ lineHeight: 1.7 }}>
        {card.scope}
      </div>
    </div>
  );
};

const ROLE_TIER_LABEL: Record<string, string> = {
  protagonist: "主角",
  key_partner: "关键伙伴",
  antagonist: "对手",
  supporting: "配角",
};

const CHAR_STATUS_LABEL: Record<string, string> = {
  alive: "存活",
  dead: "已死亡",
  missing: "失踪",
  unknown: "未知",
  not_introduced: "尚未登场",
};

const THREAD_STATE_LABEL: Record<string, string> = {
  open: "进行中",
  advancing: "推进中",
  climax: "高潮",
  closed: "已收束",
  abandoned: "已放弃",
};

const FORESHADOW_STATE_LABEL: Record<string, string> = {
  unplanted: "未埋",
  planted: "已埋",
  reinforced: "已强化",
  closed: "已回收",
  abandoned: "已放弃",
};

function statusTone(status: string): "good" | "warn" | "bad" | "neutral" {
  if (status === "alive") return "good";
  if (status === "dead") return "bad";
  if (status === "missing" || status === "unknown") return "warn";
  return "neutral";
}

function LiveStateBody({ view }: { view: CurrentStateView }) {
  const state = view.state;
  const world = state.world_snapshot;
  const tracker = state.narrative_tracker;

  const characters = Object.values(world.character_states ?? {});
  const nameOf = (id: string | null | undefined) =>
    id ? world.character_states?.[id]?.name ?? id : "—";

  const threads = Object.values(tracker.threads ?? {});
  const foreshadows = Object.values(tracker.foreshadows ?? {});
  const mysteries = Object.values(tracker.mysteries ?? {});
  const knowledge = Object.entries(world.knowledge_states ?? {});
  const events = tracker.committed_events ?? [];

  const note =
    view.source === "initial"
      ? "还没有章节定稿。这是本书的起跑线；第 1 章会从这份快照继续。"
      : view.source === "genesis_fallback"
        ? "旧项目的 v0 快照还没有运行时载荷：这里由 Genesis 确定性重建，只用于展示，不写库。"
        : "每章定稿都会追加一份完整快照；本页显示当前分支最新版本。";

  return (
    <div style={{ display: "grid", gap: 4 }}>
      <div className="live-note">
        {view.source === "genesis_fallback" && <Badge tone="warn">兼容视图</Badge>}
        <span className="muted small">{note}</span>
      </div>

      <div className="stat-row">
        <div className="stat">
          <span className="muted small">截至</span>
          <b>{view.chapter_no > 0 ? `第 ${view.chapter_no} 章` : "T=0"}</b>
        </div>
        <div className="stat">
          <span className="muted small">state_version</span>
          <b>v{view.state_version}</b>
        </div>
        <div className="stat">
          <span className="muted small">当前分支</span>
          <b>#{view.branch_no}</b>
        </div>
        <div className="stat">
          <span className="muted small">角色 / 主线 / 伏笔</span>
          <b>
            {characters.length} · {threads.length} · {foreshadows.length}
          </b>
        </div>
      </div>

      <div>
        <h4 className="section-title">世界快照</h4>
        <div className="live-facts">
          <div className="live-fact">
            <span className="live-fact-label">当前地点</span>
            <div className="live-fact-body">
              {world.active_location_env || world.active_location_id || "—"}
            </div>
          </div>
          <div className="live-fact">
            <span className="live-fact-label">世界条件</span>
            <div className="live-fact-body">
              {(world.world_conditions ?? []).length > 0 ? (
                <ul className="live-bullets">
                  {(world.world_conditions ?? []).map((condition) => (
                    <li key={condition}>{condition}</li>
                  ))}
                </ul>
              ) : (
                <span className="muted">（无）</span>
              )}
            </div>
          </div>
          <div className="live-fact">
            <span className="live-fact-label">持续压力</span>
            <div className="live-fact-body">
              {(world.active_pressures ?? []).length > 0 ? (
                <ul className="live-bullets">
                  {(world.active_pressures ?? []).map((pressure) => (
                    <li key={pressure}>{pressure}</li>
                  ))}
                </ul>
              ) : (
                <span className="muted">（无）</span>
              )}
            </div>
          </div>
        </div>
      </div>

      <div>
        <h4 className="section-title">人物</h4>
        {characters.length === 0 ? (
          <Empty>暂无角色运行时状态。</Empty>
        ) : (
          <div className="character-grid live-characters">
            {characters.map((character) => (
              <article key={character.character_id} className="character">
                <header>
                  <div>
                    <h5>{character.name}</h5>
                    <span className="muted small">
                      {ROLE_TIER_LABEL[character.role_tier] ?? character.role_tier}
                    </span>
                  </div>
                  <Badge tone={statusTone(character.status)}>
                    {CHAR_STATUS_LABEL[character.status] ?? character.status}
                  </Badge>
                </header>
                <dl className="kv small">
                  <dt>身体</dt>
                  <dd>{character.physical_condition || "—"}</dd>
                  <dt>情绪</dt>
                  <dd>{character.emotional_state || "—"}</dd>
                  <dt>位置</dt>
                  <dd>{character.current_location_id || "—"}</dd>
                  <dt>当前目标</dt>
                  <dd>{character.immediate_goal || "—"}</dd>
                </dl>
              </article>
            ))}
          </div>
        )}
      </div>

      <div>
        <h4 className="section-title">关系</h4>
        {(world.relationship_states ?? []).length === 0 ? (
          <Empty>暂无关系状态。</Empty>
        ) : (
          <div className="live-panel">
            <div className="live-items">
              {(world.relationship_states ?? []).map((relation, index) => (
                <div
                  className="live-item"
                  key={`${relation.character_ids.join("-")}-${index}`}
                >
                  <div className="live-item-main">
                    <b>{relation.character_ids.map((id) => nameOf(id)).join(" ↔ ")}</b>
                    <span className="muted small"> · {relation.relation_type}</span>
                    <div className="live-item-note muted small">
                      {relation.current_dynamic || "—"}
                    </div>
                  </div>
                  <div className="live-item-meta">
                    好感 {relation.affinity} · 信任 {relation.trust}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      <div>
        <h4 className="section-title">物品与认知</h4>
        <div className="live-facts">
          <div className="live-fact">
            <span className="live-fact-label">持有物</span>
            <div className="live-fact-body">
              {(world.inventory_states ?? []).length === 0 ? (
                <span className="muted">（无）</span>
              ) : (
                <div className="live-chips">
                  {(world.inventory_states ?? []).map((item, index) => (
                    <span
                      className="live-chip"
                      key={`${item.owner_character_id}-${item.item_id ?? item.item_name}-${index}`}
                    >
                      <b>{item.item_name}</b>
                      <span>
                        {nameOf(item.owner_character_id)} · {item.quantity_or_state}
                      </span>
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
          <div className="live-fact">
            <span className="live-fact-label">已知事实</span>
            <div className="live-fact-body">
              {knowledge.length === 0 ? (
                <span className="muted">（无）</span>
              ) : (
                <div className="live-knowledge-grid">
                  {knowledge.map(([characterId, entry]) => (
                    <article className="live-knowledge" key={characterId}>
                      <h6>{nameOf(characterId)}</h6>
                      <ul>
                        {(entry.facts ?? []).map((fact, index) => (
                          <li key={`${fact.fact_key ?? "fact"}-${index}`}>{fact.fact}</li>
                        ))}
                      </ul>
                    </article>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      <div>
        <h4 className="section-title">叙事推进</h4>
        <div className="live-facts">
          <div className="live-fact">
            <span className="live-fact-label">主线</span>
            <div className="live-fact-body">
              {threads.length === 0 ? (
                <span className="muted">（无）</span>
              ) : (
                <div className="live-items">
                  {threads.map((thread) => (
                    <div className="live-item" key={thread.thread_id}>
                      <div className="live-item-main">
                        <b>{thread.name}</b>
                      </div>
                      <div className="live-item-meta">
                        {THREAD_STATE_LABEL[thread.state] ?? thread.state} ·{" "}
                        {Math.round(Number(thread.progress) * 100)}%
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
          <div className="live-fact">
            <span className="live-fact-label">伏笔</span>
            <div className="live-fact-body">
              {foreshadows.length === 0 ? (
                <span className="muted">（无）</span>
              ) : (
                <div className="live-items">
                  {foreshadows.map((item) => (
                    <div className="live-item" key={item.foreshadow_id}>
                      <div className="live-item-main">
                        <b>{item.summary || item.foreshadow_id}</b>
                      </div>
                      <div className="live-item-meta">
                        {FORESHADOW_STATE_LABEL[item.status] ?? item.status} · 重要度{" "}
                        {item.importance}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
          <div className="live-fact">
            <span className="live-fact-label">谜题</span>
            <div className="live-fact-body">
              {mysteries.length === 0 ? (
                <span className="muted">（无）</span>
              ) : (
                <div className="live-items">
                  {mysteries.map((mystery) => (
                    <div className="live-item" key={mystery.mystery_id}>
                      <div className="live-item-main">
                        <b>{mystery.question || mystery.mystery_id}</b>
                      </div>
                      <div className="live-item-meta">
                        主角层 {mystery.protagonist_unlocked_layer} · 读者层{" "}
                        {mystery.reader_revealed_layer}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      <div>
        <h4 className="section-title">已提交事件</h4>
        {events.length === 0 ? (
          <Empty>暂无已提交事件。</Empty>
        ) : (
          <ol className="timeline">
            {events.map((event) => (
              <li key={`${event.event_seq}-${event.chapter_no}-${event.beat_no}`}>
                <span className="muted small">
                  第 {event.chapter_no} 章 · 第 {event.beat_no} 拍
                  {event.story_time_label ? ` · ${event.story_time_label}` : ""}
                </span>
                <p>{event.summary}</p>
              </li>
            ))}
          </ol>
        )}
      </div>

      <details style={{ marginTop: 6 }}>
        <summary className="muted small" style={{ cursor: "pointer" }}>
          编辑上下文（内部追踪，默认折叠）
        </summary>
        <div className="live-facts" style={{ marginTop: 8 }}>
          <div className="live-fact">
            <span className="live-fact-label">上一拍结尾</span>
            <div className="live-fact-body">
              {state.editorial_context?.last_beat_ending_state || "—"}
            </div>
          </div>
          <div className="live-fact">
            <span className="live-fact-label">下一拍禁用重复</span>
            <div className="live-fact-body">
              {(state.editorial_context?.banned_repetitions_next_beat ?? []).length > 0
                ? (state.editorial_context?.banned_repetitions_next_beat ?? []).join("、")
                : "—"}
            </div>
          </div>
        </div>
      </details>
    </div>
  );
}

export function LiveStatePanel({
  projectId,
  refreshKey,
}: {
  projectId: string;
  refreshKey: number;
}) {
  const [live, setLive] = useState<CurrentStateView | null>(null);
  const [genesis, setGenesis] = useState<GenesisView | null>(null);
  /** 开局：页尾只读展示作者最终选定的那张 t=0 卡。 */
  const [opening, setOpening] = useState<OpeningView | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      api.getCurrentState(projectId),
      api.getGenesis(projectId).catch(() => null),
      api.getOpening(projectId).catch(() => null),
    ])
      .then(([liveData, genesisData, openingData]) => {
        if (cancelled) return;
        setLive(liveData);
        setGenesis(genesisData);
        setOpening(openingData);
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

  if (loading && !live) return <Spinner label="读取实时状态…" />;
  if (error) return <Empty>{error}</Empty>;
  if (!live) return null;

  const document = genesis?.document ?? null;
  const characters = Object.values(live.state.world_snapshot.character_states ?? {}).map(
    (character) => ({ character_id: character.character_id, name: character.name }),
  );

  return (
    <div style={{ display: "grid", gap: 12 }}>
      <Card
        title="实时状态"
        subtitle="当前分支截至最后一章定稿的权威状态；章节内未定稿的草稿不并入这里。"
        actions={
          <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
            <Badge tone={live.source === "genesis_fallback" ? "warn" : "good"}>
              {live.chapter_no > 0 ? `第 ${live.chapter_no} 章定稿` : "T=0"}
            </Badge>
            <Badge tone="neutral">v{live.state_version}</Badge>
            <Badge tone="neutral">分支 #{live.branch_no}</Badge>
          </div>
        }
      >
        <LiveStateBody view={live} />
      </Card>

      <details
        style={{
          ...PANEL_STYLE,
          padding: 0,
        }}
      >
        <summary
          style={{
            cursor: "pointer",
            padding: "14px 16px",
            display: "flex",
            gap: 8,
            alignItems: "baseline",
            flexWrap: "wrap",
          }}
        >
          <b>开局时刻（只读）</b>
          <span className="muted small">T=0 快照 · 已冻结</span>
        </summary>
        <div style={{ padding: "0 16px 16px", display: "grid", gap: 12 }}>
          <div className="muted small" style={{ lineHeight: 1.7 }}>
            这里保存的是这本书的来源：作者确认过的 Genesis 文档与开局边界。它不随章节
            推进而改变，也不是「当前状态」。
          </div>

          {document === null ? (
            <div className="muted small" style={{ lineHeight: 1.7 }}>
              这本书没有 Genesis 文档：要么是建书时还没有这一列（早期项目，补不回来），
              要么是直接建的书。运行时的 T=0 快照仍然存在，只是当时那一刻的细节没有
              单独写成文档。
            </div>
          ) : !genesis?.confirmed ? (
            <div className="muted small" style={{ lineHeight: 1.7 }}>
              这份初始状态还没有被作者确认。正常流程进不到这里——建书时会拦住未确认的
              Genesis。
            </div>
          ) : (
            <GenesisCard
              document={document}
              problems={genesis.problems}
              characters={characters}
            />
          )}

          {opening?.chosen && (
            <div>
              <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 8 }}>
                <b style={{ fontSize: 13 }}>开局卡（t=0）</b>
                <Badge tone={opening.confirmed ? "good" : "warn"}>
                  {opening.confirmed ? "已确认" : "未确认"}
                </Badge>
              </div>
              <OpeningCard card={opening.chosen} />
            </div>
          )}
        </div>
      </details>
    </div>
  );
}
