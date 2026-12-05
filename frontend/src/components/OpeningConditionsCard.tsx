import React, { useState } from "react";
import type {
  AnchorOption,
  OpeningConditionsDocument,
  StoryMilestone,
} from "../types";
import { Badge, PANEL_STYLE } from "./ui";

const CARD: React.CSSProperties = PANEL_STYLE;

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };
const BODY: React.CSSProperties = { color: "var(--text)", fontSize: 13, lineHeight: 1.6 };

export function anchorConfirmed(document: OpeningConditionsDocument): boolean {
  if (!document) return false;
  const position = document.opening_anchor?.relative_position;
  if (position?.status === "confirmed" && !!position.value) return true;
  return false;
}

export function applyAnchorConfirmation(
  document: OpeningConditionsDocument,
  selectedOption?: AnchorOption | null,
): OpeningConditionsDocument {
  const options = document.anchor_options ?? [];
  const chosen = selectedOption ?? options.find((o) => o.is_recommended) ?? options[0];
  const label = chosen?.label ?? document.opening_anchor?.relative_position?.value ?? "开局锚点";
  const preview = chosen?.opening_scene_preview ?? document.opening_anchor?.description?.value ?? "";

  return {
    ...document,
    opening_anchor: {
      relative_position: { value: label, status: "confirmed", source: "user_input" },
      description: { value: preview, status: "confirmed", source: "user_input" },
    },
    anchor_options: options.map((opt) => ({
      ...opt,
      is_recommended: chosen ? opt.option_id === chosen.option_id : opt.is_recommended,
    })),
  };
}

export const OpeningConditionsCard: React.FC<{
  document: OpeningConditionsDocument;
  problems?: Array<{ field?: string; issue: string }>;
  onConfirm?: (option?: AnchorOption) => void;
  onUnlock?: () => void;
  busy?: boolean;
}> = ({ document, problems: _problems = [], onConfirm, onUnlock, busy = false }) => {
  const milestones: StoryMilestone[] = document.story_milestones ?? [];
  const options: AnchorOption[] = document.anchor_options ?? [];
  const confirmed = anchorConfirmed(document);

  const initialSelected =
    options.find((o) => o.is_recommended) ??
    (options.length > 0 ? options[0] : null);
  const [selectedOption, setSelectedOption] = useState<AnchorOption | null>(initialSelected);

  // 如果有 v2 锚点选项结构，展示轻量时间轴与开局切入点决策卡
  if (milestones.length > 0 || options.length > 0) {
    return (
      <div style={{ display: "grid", gap: 16 }}>
        {/* 1. 因果里程碑时间轴 */}
        <div style={CARD}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
            <span style={{ fontSize: 15, fontWeight: 600, color: "var(--accent)" }}>
              ⏳ 前期因果时间轴（Story Milestones）
            </span>
            <Badge tone="neutral">{milestones.length} 个里程碑</Badge>
          </div>
          <p style={{ ...MUTED, margin: "0 0 12px 0" }}>
            按因果顺序拆解的前提事件链，每个开局候选点在此时间轴上做出严格前缀/后缀切分。
          </p>
          <div style={{ display: "grid", gap: 8 }}>
            {milestones.map((m, idx) => (
              <div
                key={m.milestone_id}
                style={{
                  display: "flex",
                  alignItems: "flex-start",
                  gap: 12,
                  backgroundColor: "var(--panel)",
                  padding: "10px 12px",
                  borderRadius: 6,
                  border: "1px solid var(--line-soft)",
                }}
              >
                <span
                  style={{
                    backgroundColor: "rgba(201, 169, 107, 0.13)",
                    color: "var(--accent)",
                    fontWeight: 700,
                    fontSize: 12,
                    padding: "2px 8px",
                    borderRadius: 4,
                    border: "1px solid rgba(201, 169, 107, 0.27)",
                  }}
                >
                  {m.milestone_id}
                </span>
                <div style={{ flex: 1, ...BODY }}>
                  <span style={{ color: "var(--muted)", marginRight: 6 }}>第 {idx + 1} 阶段:</span>
                  <span>{m.summary}</span>
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* 2. 候选开局切入点（Anchor Options） */}
        <div style={CARD}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
            <span style={{ fontSize: 15, fontWeight: 600, color: "var(--good)" }}>
              🎬 开局切入点候选（Anchor Options）
            </span>
            <Badge tone={confirmed ? "good" : "warn"}>{confirmed ? "✓ 已锁定切入点" : "请选择开局时刻"}</Badge>
          </div>
          <p style={{ ...MUTED, margin: "0 0 16px 0" }}>
            请在下方选择一个最贴合商业节奏的切入点。锁定后，系统将以此为 t=0 瞬时边界生成初始世界基线。
          </p>

          <div style={{ display: "grid", gap: 12 }}>
            {options.map((opt) => {
              const isSelected = selectedOption?.option_id === opt.option_id;
              return (
                <div
                  key={opt.option_id}
                  onClick={() => {
                    if (confirmed || busy) return;
                    setSelectedOption(opt);
                  }}
                  style={{
                    backgroundColor: isSelected ? "var(--panel-2)" : "var(--panel)",
                    border: `2px solid ${isSelected ? "var(--good)" : "var(--line)"}`,
                    borderRadius: 8,
                    padding: "14px",
                    cursor: confirmed || busy ? "default" : "pointer",
                    transition: "all 0.15s ease",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 8 }}>
                    <span
                      style={{
                        backgroundColor: isSelected ? "var(--good)" : "var(--line)",
                        color: isSelected ? "var(--bg)" : "var(--text)",
                        fontWeight: 700,
                        fontSize: 13,
                        padding: "2px 10px",
                        borderRadius: 4,
                      }}
                    >
                      方案 {opt.option_id}
                    </span>
                    <span style={{ fontSize: 15, fontWeight: 600, color: "var(--text)" }}>
                      {opt.label}
                    </span>
                    {opt.is_recommended && (
                      <Badge tone="good">⭐ 推荐切入点</Badge>
                    )}
                    {isSelected && (
                      <span style={{ color: "var(--good)", fontSize: 12, marginLeft: "auto", fontWeight: 600 }}>
                        ✓ 当前选中
                      </span>
                    )}
                  </div>

                  <div style={{ ...BODY, color: "var(--text)", marginBottom: 8, backgroundColor: "var(--bg)", padding: "8px 10px", borderRadius: 4 }}>
                    <span style={{ color: "var(--muted)" }}>开局画面：</span>
                    {opt.opening_scene_preview}
                  </div>

                  <div style={{ ...MUTED, color: "var(--warn)", marginBottom: 10 }}>
                    💡 节奏抓手：{opt.pacing_note}
                  </div>

                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8, fontSize: 12 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                      <span style={{ color: "var(--good)" }}>[已发生前提]:</span>
                      {opt.occurred_milestone_ids.map((id) => (
                        <span key={id} style={{ backgroundColor: "rgba(116, 191, 156, 0.200)", color: "var(--good)", padding: "1px 6px", borderRadius: 3, border: "1px solid rgba(116, 191, 156, 0.333)" }}>
                          {id}
                        </span>
                      ))}
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 4, marginLeft: 12 }}>
                      <span style={{ color: "var(--bad)" }}>[严禁写入的未来事件]:</span>
                      {opt.excluded_milestone_ids.map((id) => (
                        <span key={id} style={{ backgroundColor: "rgba(217, 124, 109, 0.13)", color: "var(--bad)", padding: "1px 6px", borderRadius: 3, border: "1px solid rgba(217, 124, 109, 0.27)" }}>
                          {id}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {!confirmed && onConfirm && (
            <div style={{ marginTop: 16, display: "flex", alignItems: "center", gap: 12 }}>
              <button
                className="primary"
                onClick={() => {
                  if (selectedOption && onConfirm) {
                    onConfirm(selectedOption);
                  }
                }}
                disabled={busy || !selectedOption}
                style={{ padding: "8px 24px", fontSize: 14 }}
              >
                {busy ? "处理中..." : `锁定选中切入点（方案 ${selectedOption?.option_id ?? "A"}）`}
              </button>
              <span style={MUTED}>
                锁定开局时刻后，将基于此边界一键生成唯一的初始世界基线 Genesis v2.0
              </span>
            </div>
          )}

          {confirmed && onUnlock && (
            <div style={{ marginTop: 12 }}>
              <button
                className="ghost"
                onClick={onUnlock}
                disabled={busy}
                style={{ padding: "4px 12px", fontSize: 12 }}
              >
                🔓 解锁切入点（重新选择）
              </button>
            </div>
          )}
        </div>
      </div>
    );
  }

  // 兜底渲染（如果依然接收到旧版 opening_conditions）
  const anchorVal = document.opening_anchor?.relative_position?.value;
  return (
    <div style={CARD}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
        <span style={{ fontSize: 14, fontWeight: 600, color: "var(--text)" }}>开局时间锚点</span>
        <Badge tone={confirmed ? "good" : "warn"}>{confirmed ? "已确认" : "待确认"}</Badge>
      </div>
      <div style={{ ...BODY, color: "var(--warn)", marginBottom: 12 }}>
        {anchorVal || "尚未生成锚点"}
      </div>
      {!confirmed && onConfirm && (
        <button className="primary" onClick={() => onConfirm()} disabled={busy || !anchorVal}>
          确认此锚点
        </button>
      )}
    </div>
  );
};
