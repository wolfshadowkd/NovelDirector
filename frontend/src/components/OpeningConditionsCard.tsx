import React from "react";
import type { OpeningProposal, OpeningShot, OpeningVariationAxis } from "../types";
import { Badge } from "./ui";

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };

/** 一张切入点卡：只见画面；得失作为选择依据，用一行小字带过。 */
const CutCard: React.FC<{
  shot: OpeningShot;
  selected: boolean;
  disabled: boolean;
  onSelect: () => void;
}> = ({ shot, selected, disabled, onSelect }) => (
  <div
    role="radio"
    aria-checked={selected}
    tabIndex={disabled ? -1 : 0}
    onClick={() => {
      if (disabled) return;
      onSelect();
    }}
    onKeyDown={(e) => {
      if (disabled) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        onSelect();
      }
    }}
    style={{
      display: "grid",
      gap: 8,
      alignContent: "start",
      backgroundColor: selected ? "var(--panel-2)" : "var(--panel)",
      border: `2px solid ${selected ? "var(--good)" : "var(--line)"}`,
      borderRadius: 8,
      padding: "12px 14px",
      cursor: disabled ? "default" : "pointer",
      transition: "all 0.15s ease",
    }}
  >
    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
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
        切入点 {shot.option_id}
      </span>
      {shot.when && <span style={{ ...MUTED, color: "var(--accent)" }}>{shot.when}</span>}
      {shot.is_recommended && <Badge tone="good">推荐</Badge>}
    </div>

    <div style={{ fontSize: 14, lineHeight: 1.65, color: "var(--text)" }}>{shot.preview}</div>

    {(shot.pacing_gain || shot.pacing_cost) && (
      <div style={{ display: "grid", gap: 2 }}>
        {shot.pacing_gain && <div style={{ ...MUTED, color: "var(--good)" }}>＋{shot.pacing_gain}</div>}
        {shot.pacing_cost && <div style={{ ...MUTED, color: "var(--warn)" }}>－{shot.pacing_cost}</div>}
      </div>
    )}
  </div>
);

const AXIS_HINT: Record<OpeningVariationAxis, string> = {
  stage: "三个节奏不同的开场，选一个最想写的。",
  position: "场景已定，这三种是主角不同的切入时刻。",
  manual: "这是你自己写的切入点。",
};

export const OpeningConditionsCard: React.FC<{
  proposal: OpeningProposal;
  /** 已选中的切入点 id；有值时收起选择区，只显示选中的那个。 */
  chosenId?: string | null;
  problems?: Array<{ field?: string; issue: string }>;
  /** 当前高亮的切入点（受控）。作者在输入框里写字时传 null：候选项全部取消选中。 */
  selectedId?: string | null;
  onSelect?: (shot: OpeningShot) => void;
  onUnlock?: () => void;
  busy?: boolean;
}> = ({
  proposal,
  chosenId,
  problems = [],
  selectedId,
  onSelect,
  onUnlock,
  busy = false,
}) => {
  const options = proposal.options ?? [];
  const confirmed = Boolean(chosenId);
  const initial =
    options.find((o) => o.option_id === chosenId) ??
    options.find((o) => o.is_recommended) ??
    options[0] ??
    null;
  const selected = options.find((o) => o.option_id === selectedId) ?? null;

  if (confirmed) {
    const chosen = options.find((o) => o.option_id === chosenId) ?? initial;
    if (!chosen) return null;
    return (
      <div style={{ display: "grid", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <Badge tone="good">✓ 切入点 {chosen.option_id}</Badge>
          {chosen.when && <span style={MUTED}>{chosen.when}</span>}
          {onUnlock && (
            <button
              className="ghost"
              onClick={onUnlock}
              disabled={busy}
              style={{ marginLeft: "auto", padding: "2px 10px", fontSize: 11 }}
            >
              换一个
            </button>
          )}
        </div>
        <div style={{ fontSize: 14, lineHeight: 1.7 }}>{chosen.preview}</div>
      </div>
    );
  }

  return (
    <div style={{ display: "grid", gap: 10 }}>
      <p style={{ ...MUTED, margin: 0 }}>{AXIS_HINT[proposal.variation_axis]}</p>

      <div
        role="radiogroup"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
          gap: 10,
        }}
      >
        {options.map((shot) => (
          <CutCard
            key={shot.option_id}
            shot={shot}
            selected={selected?.option_id === shot.option_id}
            disabled={busy}
            onSelect={() => onSelect?.(shot)}
          />
        ))}
      </div>

      {problems.length > 0 && (
        <ul style={{ ...MUTED, color: "var(--warn)", margin: 0, paddingLeft: 18 }}>
          {problems.map((p, i) => (
            <li key={`${p.field ?? "problem"}-${i}`}>{p.issue}</li>
          ))}
        </ul>
      )}

    </div>
  );
};
