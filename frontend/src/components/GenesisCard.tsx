import React from "react";
import type {
  GenesisDocument,
  GenesisLLMOutput,
  GenesisV2,
  ManifestEntry,
} from "../types";
import { Badge, PANEL_STYLE, ITEM_STYLE } from "./ui";

const CARD: React.CSSProperties = PANEL_STYLE;

const SUB_CARD: React.CSSProperties = ITEM_STYLE;

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };
const BODY: React.CSSProperties = { color: "var(--text)", fontSize: 13, lineHeight: 1.6 };

export function isGenesisDocument(value: unknown): value is GenesisDocument {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.genesis_version === "string" &&
    typeof record.lifecycle_status === "string"
  );
}

export interface CharacterRef {
  character_id?: string;
  id?: string;
  name: string;
}

export const GenesisCard: React.FC<{
  document: GenesisDocument;
  problems?: Array<{ field?: string; issue: string }>;
  characters?: CharacterRef[];
  onConfirm?: () => void;
  busy?: boolean;
}> = ({ document, problems = [], characters = [], onConfirm, busy = false }) => {
  const isConfirmed = document.lifecycle_status === "confirmed";

  // 上游 Bible 的提示项（如 reveal_plan 缺层）由后端以"（不影响本步）"前缀带回。
  // 它们不是这步的失败原因，但也不能像以前那样把 problems 整个丢掉——
  // 作者看到空白卡片，只会在别处瞎找。
  const advisories = problems.filter((p) => p.issue?.startsWith("（不影响本步）"));
  const blockers = problems.filter((p) => !p.issue?.startsWith("（不影响本步）"));

  // 判断是否为 v2 结构
  const isV2 = "state" in document && !!(document as GenesisV2).state;
  const v2Doc = document as GenesisV2;
  const state: GenesisLLMOutput | undefined = isV2 ? v2Doc.state : undefined;
  const manifest: ManifestEntry[] = v2Doc.initialization_manifest ?? [];

  // 构建角色 ID -> 名字映射表
  const charMap: Record<string, string> = {};
  for (const c of characters) {
    const id = c.character_id || c.id;
    if (id && c.name) {
      charMap[id] = c.name;
    }
  }
  if (state?.character_states) {
    for (const cs of state.character_states) {
      if (cs.name && cs.character_id && !charMap[cs.character_id]) {
        charMap[cs.character_id] = cs.name;
      }
    }
  }

  const getCharName = (id?: string | null): string => {
    if (!id) return "未指定";
    return charMap[id] || id;
  };

  return (
    <div style={{ display: "grid", gap: 16 }}>
      {/* 头部状态条 */}
      <div
        style={{
          ...CARD,
          borderColor: isConfirmed ? "var(--good)" : "var(--warn)",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 12,
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span style={{ fontSize: 16, fontWeight: 700, color: "var(--text)" }}>
              🌍 初始世界基线（Genesis v{document.genesis_version}）
            </span>
            <Badge tone={isConfirmed ? "good" : "warn"}>
              {isConfirmed ? "✓ 已冻结基线" : "草案待确认"}
            </Badge>
            {/* 基线是推导结果，不是可编辑文档：这里没有任何字段能改，
                要动就回第 4 步重新生成。 */}
            <Badge tone="neutral">🔒 只读</Badge>
          </div>
          {v2Doc.opening_anchor_label && (
            <div style={{ ...MUTED, marginTop: 4 }}>
              开局时刻边界：<span style={{ color: "var(--accent)" }}>{v2Doc.opening_anchor_label}</span>
            </div>
          )}
        </div>

        {!isConfirmed && onConfirm && (
          <button
            className="primary"
            onClick={onConfirm}
            disabled={busy}
            style={{ padding: "8px 24px", fontSize: 14 }}
          >
            {busy ? "冻结中..." : "确认并冻结初始世界状态"}
          </button>
        )}
      </div>

      {(blockers.length > 0 || advisories.length > 0) && (
        <div style={{ display: "grid", gap: 8 }}>
          {blockers.length > 0 && (
            <div
              style={{
                ...SUB_CARD,
                borderColor: "var(--bad)",
                backgroundColor: "rgba(217, 124, 109, 0.08)",
              }}
            >
              <div style={{ color: "var(--bad)", fontWeight: 600, marginBottom: 6 }}>
                初始状态有 {blockers.length} 处需要处理
              </div>
              <ul style={{ margin: 0, paddingLeft: 20, ...BODY }}>
                {blockers.map((p, i) => (
                  <li key={i}>
                    {p.field ? <b>{p.field}：</b> : null}
                    {p.issue}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {advisories.length > 0 && (
            <div
              style={{
                ...SUB_CARD,
                borderColor: "var(--warn)",
                backgroundColor: "rgba(210, 153, 34, 0.08)",
              }}
            >
              <div style={{ color: "var(--warn)", fontWeight: 600, marginBottom: 6 }}>
                来自 Novel Bible 的 {advisories.length} 条提示（不影响本步）
              </div>
              <ul style={{ margin: 0, paddingLeft: 20, ...MUTED }}>
                {advisories.map((p, i) => (
                  <li key={i}>{p.issue.replace("（不影响本步）", "")}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {isV2 && state ? (
        <>
          {/* 1. 开局场景与宏观世界条件 */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 16 }}>
            <div style={CARD}>
              <div style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)", marginBottom: 8 }}>
                📍 开局落脚场景（Starting Location）
              </div>
              <div style={SUB_CARD}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                  <span style={{ color: "var(--text)", fontWeight: 600 }}>{state.starting_location.name}</span>
                  <span style={{ fontFamily: "monospace", fontSize: 11, color: "var(--muted)" }}>
                    ({state.starting_location.location_id})
                  </span>
                </div>
                <div style={{ ...BODY, color: "var(--muted)" }}>
                  {state.starting_location.environment}
                </div>
              </div>
            </div>

            <div style={CARD}>
              <div style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)", marginBottom: 8 }}>
                🌐 t=0 客观世界条件（World Conditions）
              </div>
              <div style={{ display: "grid", gap: 6 }}>
                {state.world_conditions.map((wc, i) => (
                  <div key={i} style={{ ...SUB_CARD, padding: "8px 12px", ...BODY }}>
                    • {wc}
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* 2. 核心人物 t=0 状态 */}
          <div style={CARD}>
            <div style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)", marginBottom: 12 }}>
              👥 核心人物开局瞬间状态（Character States）
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 12 }}>
              {state.character_states.map((cs) => {
                const name = getCharName(cs.character_id);
                return (
                  <div key={cs.character_id} style={SUB_CARD}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span style={{ color: "var(--text)", fontWeight: 600, fontSize: 14 }}>
                          {name}
                        </span>
                        <span style={{ fontFamily: "monospace", fontSize: 11, color: "var(--muted)" }}>
                          ({cs.character_id})
                        </span>
                      </div>
                      <Badge tone={cs.existence === "active_on_stage" ? "good" : "neutral"}>
                        {cs.existence === "active_on_stage" ? "在场登场" : cs.existence}
                      </Badge>
                    </div>
                    <div style={{ display: "grid", gap: 4, fontSize: 12 }}>
                      <div>
                        <span style={{ color: "var(--muted)" }}>身体状态: </span>
                        <span style={{ color: "var(--text)" }}>{cs.physical_condition || "正常"}</span>
                      </div>
                      <div>
                        <span style={{ color: "var(--muted)" }}>即时情绪: </span>
                        <span style={{ color: "var(--text)" }}>{cs.emotional_state || "平静"}</span>
                      </div>
                      <div>
                        <span style={{ color: "var(--muted)" }}>眼前目标: </span>
                        <span style={{ color: "var(--warn)" }}>{cs.immediate_goal || "暂无"}</span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* 3. 初始人物关系与即时压力 */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 16 }}>
            <div style={CARD}>
              <div style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)", marginBottom: 8 }}>
                🤝 已确立的人物关系（Relationships）
              </div>
              {state.relationship_states.length === 0 ? (
                <div style={{ ...MUTED, padding: "8px 0" }}>开局暂无复杂二人关系设定</div>
              ) : (
                <div style={{ display: "grid", gap: 8 }}>
                  {state.relationship_states.map((r, i) => (
                    <div key={i} style={SUB_CARD}>
                      <div style={{ color: "var(--accent)", fontSize: 13, fontWeight: 600, marginBottom: 4, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span>{r.character_ids.map((id) => getCharName(id)).join(" ↔ ")}</span>
                        <span style={{ fontFamily: "monospace", fontSize: 11, color: "var(--muted)", fontWeight: 400 }}>
                          ({r.character_ids.join(" ↔ ")})
                        </span>
                      </div>
                      <div style={BODY}>{r.current_dynamic}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div style={CARD}>
              <div style={{ fontSize: 14, fontWeight: 600, color: "var(--bad)", marginBottom: 8 }}>
                ⚠️ 开局即时压力与威胁（Active Pressures）
              </div>
              <div style={{ display: "grid", gap: 6 }}>
                {state.active_pressures.map((p, i) => (
                  <div key={i} style={{ ...SUB_CARD, borderColor: "rgba(217, 124, 109, 0.27)", backgroundColor: "rgba(217, 124, 109, 0.07)", color: "var(--bad)" }}>
                    🔥 {p}
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* 4. 物资持有与认知边界 */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 16 }}>
            <div style={CARD}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                <span style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)" }}>
                  🎒 初始物资清单（Inventory）
                </span>
                {state.empty_inventory_confirmed && (
                  <Badge tone="warn">确认为空: {state.empty_inventory_reason}</Badge>
                )}
              </div>
              {state.inventory_states.length === 0 ? (
                <div style={{ ...MUTED, padding: "8px 0" }}>
                  {state.empty_inventory_confirmed ? "已确认为空身无长物" : "资料未提及开局物资，留待剧情补充"}
                </div>
              ) : (
                <div style={{ display: "grid", gap: 6 }}>
                  {state.inventory_states.map((inv, i) => (
                    <div key={i} style={{ ...SUB_CARD, display: "flex", justifyContent: "space-between" }}>
                      <div>
                        <span style={{ fontWeight: 600, color: "var(--text)" }}>{inv.item_name}</span>
                        {inv.item_id && (
                          <span style={{ fontFamily: "monospace", fontSize: 11, color: "var(--accent)", marginLeft: 6 }}>
                            [{inv.item_id}]
                          </span>
                        )}
                        <div style={{ ...MUTED, fontSize: 11, marginTop: 2 }}>
                          持有者: <span style={{ color: "var(--text)", fontWeight: 500 }}>{getCharName(inv.owner_character_id)}</span>
                          {inv.owner_character_id && (
                            <span style={{ fontFamily: "monospace", fontSize: 10, color: "var(--muted)", marginLeft: 4 }}>
                              ({inv.owner_character_id})
                            </span>
                          )}
                        </div>
                      </div>
                      <span style={{ color: "var(--muted)", fontSize: 12 }}>{inv.state_note}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div style={CARD}>
              <div style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)", marginBottom: 8 }}>
                🧠 t=0 角色认知事实（Knowledge States）
              </div>
              {state.knowledge_states.length === 0 ? (
                <div style={{ ...MUTED, padding: "8px 0" }}>认知基线沿用常识</div>
              ) : (
                <div style={{ display: "grid", gap: 8 }}>
                  {state.knowledge_states.map((k) => (
                    <div key={k.character_id} style={SUB_CARD}>
                      <div style={{ color: "var(--accent)", fontSize: 13, fontWeight: 600, marginBottom: 6, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span>角色: {getCharName(k.character_id)}</span>
                        <span style={{ fontFamily: "monospace", fontSize: 11, color: "var(--muted)", fontWeight: 400 }}>
                          ({k.character_id})
                        </span>
                        <span style={{ fontSize: 12, color: "var(--muted)", fontWeight: 400 }}>已知事实</span>
                      </div>
                      <ul style={{ margin: "0 0 0 16px", padding: 0 }}>
                        {k.known_facts.map((fact, fi) => (
                          <li key={fi} style={{ ...BODY, fontSize: 12 }}>{fact}</li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* 5. 确定性计算的 Manifest 域初始化清单 */}
          <div style={CARD}>
            <div style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)", marginBottom: 8 }}>
              📋 确定性状态域初始化清单（Initialization Manifest）
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))", gap: 8 }}>
              {manifest.map((m) => (
                <div key={m.domain} style={{ ...SUB_CARD, padding: "8px 12px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                    <span style={{ fontFamily: "monospace", fontSize: 12, color: "var(--text)" }}>{m.domain}</span>
                    <Badge tone={m.status === "initialized" ? "good" : m.status === "initialized_empty" ? "warn" : "neutral"}>
                      {m.status === "initialized" ? "已初始化" : m.status === "initialized_empty" ? "确认为空" : "未初始化"}
                    </Badge>
                  </div>
                  <div style={{ ...MUTED, fontSize: 11 }}>{m.reason}</div>
                </div>
              ))}
            </div>
          </div>
        </>
      ) : (
        /* 兜底旧版渲染 */
        <div style={CARD}>
          <div style={BODY}>已接收旧版 Genesis 资产数据。</div>
        </div>
      )}
    </div>
  );
};
