import React, { useState } from "react";
import type { OpeningProposal, OpeningShot, OpeningVariationAxis } from "../types";
import { Badge, PANEL_STYLE } from "./ui";

const CARD: React.CSSProperties = PANEL_STYLE;

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };

/** 一张镜头卡：只见「第一画面」，优势/代价作为选择的依据，不渲染成设定。 */
const ShotCard: React.FC<{
  shot: OpeningShot;
  selected: boolean;
  disabled: boolean;
  onSelect: () => void;
}> = ({ shot, selected, disabled, onSelect }) => (
  <div
    onClick={() => {
      if (disabled) return;
      onSelect();
    }}
    style={{
      display: "grid",
      gap: 8,
      alignContent: "start",
      backgroundColor: selected ? "var(--panel-2)" : "var(--panel)",
      border: `2px solid ${selected ? "var(--good)" : "var(--line)"}`,
      borderRadius: 8,
      padding: 14,
      cursor: disabled ? "default" : "pointer",
      transition: "all 0.15s ease",
    }}
  >
    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
      <span
        style={{
          backgroundColor: selected ? "var(--good)" : "var(--line)",
          color: selected ? "var(--bg)" : "var(--text)",
          fontWeight: 700,
          fontSize: 12,
          padding: "1px 8px",
          borderRadius: 4,
        }}
      >
        镜头 {shot.option_id}
      </span>
      {shot.when && <span style={{ ...MUTED, color: "var(--accent)" }}>{shot.when}</span>}
      {shot.is_recommended && <Badge tone="good">⭐ 推荐</Badge>}
    </div>

    <div style={{ fontSize: 14, lineHeight: 1.6, color: "var(--text)" }}>{shot.preview}</div>

    <div style={{ display: "grid", gap: 2, borderTop: "1px solid var(--line-soft)", paddingTop: 8 }}>
      {shot.pacing_gain && (
        <div style={{ ...MUTED, color: "var(--good)" }}>＋ {shot.pacing_gain}</div>
      )}
      {shot.pacing_cost && (
        <div style={{ ...MUTED, color: "var(--warn)" }}>－ {shot.pacing_cost}</div>
      )}
    </div>

    {selected && (
      <div style={{ ...MUTED, color: "var(--good)", fontWeight: 600 }}>✓ 当前选中</div>
    )}
  </div>
);

const AXIS_HINT: Record<OpeningVariationAxis, string> = {
  stage: "三个节奏完全不同的开场：换个景，也换个切入方式。选一个最想写的。",
  position: "场景已经定了，这三个是三种不同的切入时刻。选一个最想写的。",
  manual: "这是你自己写的那句开局。确认它就按这一刻开始。",
};

export const OpeningConditionsCard: React.FC<{
  proposal: OpeningProposal;
  /** 已选中的镜头 id；有值时收起选择区，只显示选中的那个。 */
  chosenId?: string | null;
  problems?: Array<{ field?: string; issue: string }>;
  onChoose?: (shot: OpeningShot) => void;
  onUnlock?: () => void;
  busy?: boolean;
}> = ({ proposal, chosenId, problems = [], onChoose, onUnlock, busy = false }) => {
  const options = proposal.options ?? [];
  const confirmed = Boolean(chosenId);
  const initial =
    options.find((o) => o.option_id === chosenId) ??
    options.find((o) => o.is_recommended) ??
    options[0] ??
    null;
  const [selected, setSelected] = useState<OpeningShot | null>(initial);

  if (confirmed) {
    const chosen = options.find((o) => o.option_id === chosenId) ?? initial;
    if (!chosen) return null;
    return (
      <div style={CARD}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
          <span style={{ fontSize: 14, fontWeight: 600, color: "var(--good)" }}>
            🎬 开局已选定
          </span>
          {chosen.when && <span style={MUTED}>{chosen.when}</span>}
        </div>
        <div style={{ fontSize: 14, lineHeight: 1.7 }}>{chosen.preview}</div>
        {onUnlock && (
          <div style={{ marginTop: 10 }}>
            <button
              className="ghost"
              onClick={onUnlock}
              disabled={busy}
              style={{ padding: "4px 12px", fontSize: 12 }}
            >
              🔓 换一个开局
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div style={CARD}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
        <span style={{ fontSize: 14, fontWeight: 600, color: "var(--accent)" }}>
          🎬 开局镜头
        </span>
        <Badge tone="neutral">{options.length} 个方案</Badge>
      </div>
      <p style={{ ...MUTED, margin: "0 0 12px 0" }}>{AXIS_HINT[proposal.variation_axis]}</p>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: `repeat(auto-fit, minmax(220px, 1fr))`,
          gap: 10,
        }}
      >
        {options.map((shot) => (
          <ShotCard
            key={shot.option_id}
            shot={shot}
            selected={selected?.option_id === shot.option_id}
            disabled={busy}
            onSelect={() => setSelected(shot)}
          />
        ))}
      </div>

      {problems.length > 0 && (
        <ul style={{ ...MUTED, color: "var(--warn)", margin: "10px 0 0 0", paddingLeft: 18 }}>
          {problems.map((p, i) => (
            <li key={`${p.field ?? "problem"}-${i}`}>{p.issue}</li>
          ))}
        </ul>
      )}

      {onChoose && (
        <div style={{ marginTop: 14, display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <button
            className="primary"
            onClick={() => selected && onChoose(selected)}
            disabled={busy || !selected}
            style={{ padding: "7px 20px", fontSize: 13 }}
          >
            {busy
              ? "正在生成故事圣经与初始状态..."
              : `就按镜头 ${selected?.option_id ?? "A"} 开始 →`}
          </button>
          <span style={MUTED}>选定后一次生成故事圣经骨架与 t=0 初始状态。</span>
        </div>
      )}
    </div>
  );
};
