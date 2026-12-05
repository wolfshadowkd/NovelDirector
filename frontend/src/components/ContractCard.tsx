import React from "react";
import type {
  ContractDocument,
  StoryContractV2,
} from "../types";
import { Badge, PANEL_STYLE } from "./ui";

export function isContractV2(value: unknown): value is StoryContractV2 {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  return v.contract_version === "2.0" && Array.isArray(v.timeline_guards);
}

const CARD: React.CSSProperties = PANEL_STYLE;

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };
const BODY: React.CSSProperties = { color: "var(--text)", fontSize: 13, lineHeight: 1.6 };

export const ContractCard: React.FC<{
  document?: StoryContractV2 | ContractDocument;
  contract?: StoryContractV2 | ContractDocument;
  problems?: Array<{ rule_id?: string; issue: string } | string>;
  milestones?: Array<{ milestone_id: string; summary: string }>;
  onConfirm?: () => void;
  busy?: boolean;
}> = ({
  document: docProp,
  contract: contractProp,
  problems = [],
  milestones = [],
  onConfirm,
  busy = false,
}) => {
  const document = docProp ?? contractProp;
  if (!document) return null;

  const milestoneMap = React.useMemo(() => {
    const map: Record<string, string> = {};
    for (const m of milestones) {
      if (m.milestone_id && m.summary) {
        map[m.milestone_id.trim()] = m.summary.trim();
      }
    }
    return map;
  }, [milestones]);

  const resolveEventText = (raw: string) => {
    const trimmed = raw.trim();
    if (milestoneMap[trimmed]) {
      return `${trimmed}：${milestoneMap[trimmed]}`;
    }
    return raw;
  };

  if (isContractV2(document)) {
    const isStructural = document.contract_stage === "structural";
    const so = document.structural_obligations;

    return (
      <div style={{ display: "grid", gap: 16 }}>
        {problems.length > 0 && (
          <div
            style={{
              backgroundColor: "#2d1b00",
              border: "1px solid var(--warn)",
              borderRadius: 8,
              padding: "10px 14px",
              color: "#f0b72f",
              fontSize: 12,
            }}
          >
            <strong>契约检查提示：</strong>
            <ul style={{ margin: "4px 0 0 16px", padding: 0 }}>
              {problems.map((p, idx) => (
                <li key={idx}>{typeof p === "string" ? p : `${p.rule_id ? `[${p.rule_id}] ` : ""}${p.issue}`}</li>
              ))}
            </ul>
          </div>
        )}

        {/* 顶部标题栏 */}
        <div style={CARD}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 8, flexWrap: "wrap" }}>
            <span style={{ fontSize: 16, fontWeight: 700, color: "var(--text)" }}>
              ⚖️ 创作契约（Story Contract v2.0）
            </span>
            <Badge tone={isStructural ? "good" : "accent"}>
              {isStructural ? "Phase 2: 结构性契约 (Structural)" : "Phase 1: 基础创作契约 (Baseline)"}
            </Badge>
            {/* 契约由代码从圣经 + 初始基线确定性编译，页面上没有可改字段。 */}
            <Badge tone="neutral">🔒 只读</Badge>
          </div>
          <p style={{ ...MUTED, margin: 0 }}>
            硬约束 100% 由代码确定性编译自小说圣经与初始基线，LLM 提炼角色防 OOC 红线与文风防线。
          </p>
        </div>

        {/* 1. 时间线禁区 (Timeline Guards) */}
        <div style={CARD}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
            <span style={{ fontSize: 14, fontWeight: 600, color: "var(--bad)" }}>
              ⏳ 时间线禁区（Timeline Guards · 编译自 Genesis 排除事件）
            </span>
            <Badge tone="bad">{document.timeline_guards.length} 条硬门禁</Badge>
          </div>
          <p style={{ ...MUTED, marginBottom: 12 }}>
            开局时刻尚未发生的关键剧情事件。在正文或状态中正式提交之前，严格禁止下游节点提前剧透或将其作为已知事实。
          </p>
          <div style={{ display: "grid", gap: 8 }}>
            {document.timeline_guards.map((tg) => (
              <div
                key={tg.guard_id}
                style={{
                  backgroundColor: "var(--panel)",
                  padding: "10px 12px",
                  borderRadius: 6,
                  border: "1px solid rgba(217, 124, 109, 0.27)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                  <span
                    style={{
                      backgroundColor: "rgba(217, 124, 109, 0.13)",
                      color: "var(--bad)",
                      fontSize: 11,
                      fontWeight: 700,
                      padding: "1px 6px",
                      borderRadius: 3,
                    }}
                  >
                    {tg.guard_id}
                  </span>
                  <strong style={{ color: "var(--text)", fontSize: 13 }}>
                    事件：「{resolveEventText(tg.event_description)}」
                  </strong>
                  <span
                    style={{
                      marginLeft: "auto",
                      fontSize: 11,
                      color: tg.unlocked ? "var(--good)" : "var(--bad)",
                      fontWeight: 600,
                    }}
                  >
                    {tg.unlocked ? "🔓 已解锁" : "🔒 门禁生效中（禁止提前写入）"}
                  </span>
                </div>
                <div style={{ fontSize: 12, color: "var(--muted)" }}>
                  {milestoneMap[tg.event_description.trim()]
                    ? tg.blocking_rule.replace(
                        `「${tg.event_description}」`,
                        `「${resolveEventText(tg.event_description)}」`,
                      )
                    : tg.blocking_rule}
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* 2. 剧透保密锁 (Secrecy Guards) */}
        {document.secrecy_guards.length > 0 && (
          <div style={CARD}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
              <span style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)" }}>
                🔒 剧透保密锁（Secrecy Guards · 编译自 Bible 核心谜题）
              </span>
              <Badge tone="neutral">{document.secrecy_guards.length} 项秘密保护</Badge>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {document.secrecy_guards.map((sg) => (
                <div
                  key={sg.mystery_id}
                  style={{
                    backgroundColor: "var(--panel)",
                    padding: "10px 12px",
                    borderRadius: 6,
                    border: "1px solid var(--line)",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                    <span style={{ color: "var(--accent)", fontSize: 11, fontWeight: 700 }}>
                      谜题：{sg.mystery_id}
                    </span>
                    <Badge tone="neutral">揭秘阶段: {sg.reveal_stage}</Badge>
                  </div>
                  <div style={{ fontSize: 12, color: "var(--text)" }}>
                    <span style={{ color: "var(--muted)" }}>揭秘前严禁泄漏事实：</span>
                    {sg.must_hide_items.join("；")}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 3. 规则与能力上限 (Rule Ceilings) */}
        {document.rule_ceilings.length > 0 && (
          <div style={CARD}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
              <span style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)" }}>
                ⚡ 规则与能力上限（Rule Ceilings · 编译自 World Rules & Power Systems）
              </span>
              <Badge tone="neutral">{document.rule_ceilings.length} 条边界</Badge>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {document.rule_ceilings.map((rc) => (
                <div
                  key={rc.source_id}
                  style={{
                    backgroundColor: "var(--panel)",
                    padding: "8px 12px",
                    borderRadius: 6,
                    border: "1px solid var(--line-soft)",
                    fontSize: 12,
                  }}
                >
                  <strong style={{ color: "var(--accent)", marginRight: 8 }}>[{rc.name}]</strong>
                  <span style={{ color: "var(--text)" }}>{rc.constraint}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 4. 角色防 OOC 红线 (Character Voice Guards) */}
        <div style={CARD}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
            <span style={{ fontSize: 14, fontWeight: 600, color: "var(--good)" }}>
              🎭 角色防 OOC 红线（Character Voice Guards · 语言指纹与性格防线）
            </span>
            <Badge tone="good">{document.character_voice_guards.length} 位角色</Badge>
          </div>
          <div style={{ display: "grid", gap: 10 }}>
            {document.character_voice_guards.map((cg) => (
              <div
                key={cg.character_id}
                style={{
                  backgroundColor: "var(--panel)",
                  padding: "10px 14px",
                  borderRadius: 6,
                  border: "1px solid rgba(116, 191, 156, 0.267)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                  <strong style={{ color: "var(--text)", fontSize: 13 }}>
                    {cg.character_name}
                  </strong>
                  <span style={{ color: "var(--muted)", fontSize: 11 }}>({cg.character_id})</span>
                </div>
                <div style={{ display: "grid", gap: 4, fontSize: 12 }}>
                  <div style={{ display: "flex", gap: 6, alignItems: "flex-start" }}>
                    <span style={{ color: "var(--good)", whiteSpace: "nowrap" }}>✓ 必须体现：</span>
                    <span style={{ color: "var(--text)" }}>{cg.must_reflect.join("； ")}</span>
                  </div>
                  <div style={{ display: "flex", gap: 6, alignItems: "flex-start" }}>
                    <span style={{ color: "var(--bad)", whiteSpace: "nowrap" }}>✕ 严禁违背：</span>
                    <span style={{ color: "var(--bad)" }}>{cg.forbidden_ooc.join("； ")}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* 5. 全书文风与基调护栏 (Style & Tone Guard) */}
        <div style={CARD}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
            <span style={{ fontSize: 14, fontWeight: 600, color: "var(--warn)" }}>
              🖋️ 全书文风与基调护栏（Style & Tone Guard）
            </span>
          </div>
          <div style={{ display: "grid", gap: 8 }}>
            <div style={{ backgroundColor: "var(--panel)", padding: "10px 12px", borderRadius: 6 }}>
              <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 4 }}>可执行写法动作约束：</div>
              <ul style={{ margin: 0, paddingLeft: 18, color: "var(--text)", fontSize: 12 }}>
                {document.style_and_tone_guard.tone_rules.map((rule, idx) => (
                  <li key={idx}>{rule}</li>
                ))}
              </ul>
            </div>
            {document.style_and_tone_guard.banned_jargon_or_cliches.length > 0 && (
              <div style={{ backgroundColor: "var(--panel)", padding: "10px 12px", borderRadius: 6 }}>
                <div style={{ fontSize: 12, color: "var(--bad)", marginBottom: 4 }}>🚫 破坏基调的禁词/套话表：</div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {document.style_and_tone_guard.banned_jargon_or_cliches.map((word, idx) => (
                    <span
                      key={idx}
                      style={{
                        backgroundColor: "rgba(217, 124, 109, 0.13)",
                        color: "var(--bad)",
                        border: "1px solid rgba(217, 124, 109, 0.27)",
                        padding: "1px 6px",
                        borderRadius: 3,
                        fontSize: 11,
                      }}
                    >
                      {word}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* 6. 创作边界与未决字段 */}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div style={CARD}>
            <div style={{ fontSize: 13, fontWeight: 600, color: "var(--good)", marginBottom: 6 }}>
              🛡️ 必须保留 (Must Preserve)
            </div>
            <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: "var(--text)" }}>
              {document.must_preserve.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </div>
          <div style={CARD}>
            <div style={{ fontSize: 13, fontWeight: 600, color: "var(--bad)", marginBottom: 6 }}>
              ⛔ 严格避免 (Must Avoid)
            </div>
            <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: "var(--bad)" }}>
              {document.must_avoid.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </div>
        </div>

        {/* 7. Phase 2 结构性义务（若已升级为 structural） */}
        {isStructural && so && (
          <div style={{ ...CARD, borderColor: "rgba(201, 169, 107, 0.53)", backgroundColor: "var(--bg)" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
              <span style={{ fontSize: 15, fontWeight: 700, color: "var(--accent)" }}>
                🏗️ 结构性履约责任（Phase 2: Structural Obligations）
              </span>
              <Badge tone="accent">{so.chapter_obligations.length} 章细纲硬约束</Badge>
            </div>

            <div style={{ display: "grid", gap: 10 }}>
              {so.required_resolutions.length > 0 && (
                <div>
                  <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 4 }}>结局必须解答：</div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {so.required_resolutions.map((res, idx) => (
                      <span key={idx} style={{ backgroundColor: "var(--panel)", padding: "2px 8px", borderRadius: 4, fontSize: 12, color: "var(--text)", border: "1px solid var(--line)" }}>
                        ❓ {res}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {so.prohibited_endings.length > 0 && (
                <div>
                  <div style={{ fontSize: 12, color: "var(--bad)", marginBottom: 4 }}>严禁结局走向：</div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {so.prohibited_endings.map((p, idx) => (
                      <span key={idx} style={{ backgroundColor: "rgba(217, 124, 109, 0.13)", color: "var(--bad)", padding: "2px 8px", borderRadius: 4, fontSize: 12, border: "1px solid rgba(217, 124, 109, 0.27)" }}>
                        🚫 {p}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {so.foreshadow_windows.length > 0 && (
                <div>
                  <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 4 }}>伏笔履约窗口：</div>
                  <div style={{ display: "grid", gap: 4 }}>
                    {so.foreshadow_windows.map((fw) => (
                      <div key={fw.foreshadow_id} style={{ backgroundColor: "var(--panel)", padding: "6px 10px", borderRadius: 4, fontSize: 12, color: "var(--text)" }}>
                        <span style={{ color: "var(--accent)", marginRight: 6 }}>[{fw.foreshadow_id}]</span>
                        <span>{fw.description}</span>
                        <span style={{ color: "var(--muted)", marginLeft: 8 }}>
                          (第 {fw.plant_by_chapter} 章铺设，第 {fw.no_reveal_before_chapter} 章前不解密{fw.close_by_chapter ? `，第 ${fw.close_by_chapter} 章前回收` : ""})
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div>
                <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 6 }}>单章必达路标 (Waypoints)：</div>
                <div style={{ display: "grid", gap: 6 }}>
                  {so.chapter_obligations.map((co) => {
                    const points = co.waypoints?.length ? co.waypoints : (co.must_happen || []);
                    return (
                      <div key={co.chapter_no} style={{ backgroundColor: "var(--panel)", padding: "8px 10px", borderRadius: 4, fontSize: 12 }}>
                        <strong style={{ color: "var(--accent)", marginRight: 8 }}>第 {co.chapter_no} 章：</strong>
                        <span style={{ color: "var(--text)" }}>{points.join("； ")}</span>
                        {co.turn_count_range && (
                          <span style={{ color: "#79c0ff", marginLeft: 8 }}>[{co.turn_count_range[0]}~{co.turn_count_range[1]} 回合]</span>
                        )}
                        <span style={{ color: "var(--warn)", marginLeft: 8 }}>[钩子: {co.hook_type}]</span>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 底部确认操作按钮 */}
        {onConfirm && (
          <div style={{ marginTop: 12, display: "flex", alignItems: "center", gap: 12 }}>
            <button
              className="primary"
              onClick={onConfirm}
              disabled={busy}
              style={{ padding: "8px 24px", fontSize: 14 }}
            >
              {busy ? "处理中..." : "✓ 确认创作契约并进入规划（下一步）"}
            </button>
            <span style={MUTED}>
              确认后将锁定硬约束与防 OOC 护栏，进入第 5 步架构与细纲规划。
            </span>
          </div>
        )}
      </div>
    );
  }

  // 兜底渲染（如果依然接收到旧版 ContractDocument）
  const rules = (document as ContractDocument).rules ?? [];
  return (
    <div style={CARD}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
        <span style={{ fontSize: 15, fontWeight: 600, color: "var(--text)" }}>
          📜 创作契约（Baseline Contract v0 兼容视图）
        </span>
        <Badge tone="neutral">{rules.length} 条规则</Badge>
      </div>
      <div style={{ display: "grid", gap: 8 }}>
        {rules.map((r, idx) => (
          <div key={idx} style={{ backgroundColor: "var(--panel)", padding: "8px 12px", borderRadius: 4, ...BODY }}>
            <strong style={{ color: "var(--accent)", marginRight: 6 }}>[{r.rule_id || `CR-${idx + 1}`}]</strong>
            <span>{r.statement}</span>
          </div>
        ))}
      </div>
      {onConfirm && (
        <div style={{ marginTop: 12 }}>
          <button className="primary" onClick={onConfirm} disabled={busy} style={{ padding: "8px 20px" }}>
            确认契约
          </button>
        </div>
      )}
    </div>
  );
};
