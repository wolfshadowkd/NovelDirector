import React, { useState } from "react";
import type { OpeningOption, OpeningProposal, OpeningVariationAxis } from "../types";
import { Badge, PANEL_STYLE } from "./ui";

const CARD: React.CSSProperties = PANEL_STYLE;

const MUTED: React.CSSProperties = { color: "var(--muted)", fontSize: 12, lineHeight: 1.6 };
const BODY: React.CSSProperties = { color: "var(--text)", fontSize: 13, lineHeight: 1.6 };

/** 一组横向标签（手里有什么 / 知道什么 / 在场的人）。空数组不渲染。 */
const Chips: React.FC<{ label: string; items: string[]; tone?: string }> = ({
  label,
  items,
  tone = "var(--muted)",
}) => {
  if (!items.length) return null;
  return (
    <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6, fontSize: 12 }}>
      <span style={{ color: tone }}>{label}</span>
      {items.map((item) => (
        <span
          key={item}
          style={{
            backgroundColor: "var(--bg)",
            color: "var(--text)",
            padding: "1px 7px",
            borderRadius: 3,
            border: "1px solid var(--line-soft)",
          }}
        >
          {item}
        </span>
      ))}
    </div>
  );
};

/** 一张 t=0 卡的正文。选卡与已选预览共用这一份，不改两处。 */
const OpeningCardBody: React.FC<{ option: OpeningOption }> = ({ option }) => {
  const cast = (option.on_stage ?? []).map((c) => {
    const detail = [c.position, c.condition].filter(Boolean).join("，");
    return detail ? `${c.name}（${detail}）` : c.name;
  });
  return (
    <div style={{ display: "grid", gap: 8 }}>
      <div
        style={{
          ...BODY,
          backgroundColor: "var(--bg)",
          padding: "8px 10px",
          borderRadius: 4,
        }}
      >
        <div>
          <span style={{ color: "var(--accent)" }}>📍 舞台：</span>
          {option.stage.location}
          {option.stage.era ? <span style={MUTED}>（{option.stage.era}）</span> : null}
        </div>
        {option.stage.local_rules.length > 0 && (
          <div style={{ marginTop: 4 }}>
            <span style={{ color: "var(--accent)" }}>📜 此刻生效的规矩：</span>
            {option.stage.local_rules.join("；")}
          </div>
        )}
        <div style={{ marginTop: 4 }}>
          <span style={{ color: "var(--accent)" }}>🧍 主角此刻：</span>
          {[option.protagonist.position, option.protagonist.condition]
            .filter(Boolean)
            .join("；") || "在场"}
        </div>
      </div>
      <Chips label="手里/身上：" items={option.protagonist.holding ?? []} />
      <Chips label="已知：" items={option.protagonist.knows ?? []} />
      <Chips label="此刻在场：" items={cast} tone="var(--good)" />
      {option.immediate_pressure && (
        <div style={{ ...MUTED, color: "var(--warn)" }}>
          ⏳ 正在逼近：{option.immediate_pressure}
        </div>
      )}
      {option.first_conflict && (
        <div style={{ ...MUTED, color: "var(--bad)" }}>
          ⚔️ 眼前的冲突：{option.first_conflict}
        </div>
      )}
    </div>
  );
};

const AXIS_HINT: Record<OpeningVariationAxis, string> = {
  stage: "同一个主角、同一套核心机制，落在这三个不同的舞台上。选一个最想写的开局。",
  position: "舞台已经定了，这三个方案是主角此刻三种不同的处境。选一个最想写的开局。",
  manual: "这是你手写的开局实例化成的 t=0 卡。确认它就是故事开始那一刻。",
};

export const OpeningConditionsCard: React.FC<{
  proposal: OpeningProposal;
  /** 已选中的选项 id；有值时把选择区收起，只显示选中卡。 */
  chosenId?: string | null;
  problems?: Array<{ field?: string; issue: string }>;
  onChoose?: (option: OpeningOption) => void;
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
  const [selectedOption, setSelectedOption] = useState<OpeningOption | null>(initial);

  if (confirmed) {
    const chosen = options.find((o) => o.option_id === chosenId) ?? initial;
    if (!chosen) return null;
    return (
      <div style={CARD}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
          <span style={{ fontSize: 15, fontWeight: 600, color: "var(--good)" }}>
            🎬 已选定的开局
          </span>
          <Badge tone="good">✓ {chosen.label}</Badge>
        </div>
        <OpeningCardBody option={chosen} />
        {onUnlock && (
          <div style={{ marginTop: 12 }}>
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
    <div style={{ display: "grid", gap: 16 }}>
      <div style={CARD}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
          <span style={{ fontSize: 15, fontWeight: 600, color: "var(--accent)" }}>
            🎬 开局候选（t=0）
          </span>
          <Badge tone="neutral">{options.length} 个方案</Badge>
          <Badge tone="warn">请选择开局</Badge>
        </div>
        <p style={{ ...MUTED, margin: "0 0 12px 0" }}>{AXIS_HINT[proposal.variation_axis]}</p>

        <div style={{ display: "grid", gap: 12 }}>
          {options.map((opt) => {
            const isSelected = selectedOption?.option_id === opt.option_id;
            return (
              <div
                key={opt.option_id}
                onClick={() => {
                  if (busy) return;
                  setSelectedOption(opt);
                }}
                style={{
                  backgroundColor: isSelected ? "var(--panel-2)" : "var(--panel)",
                  border: `2px solid ${isSelected ? "var(--good)" : "var(--line)"}`,
                  borderRadius: 8,
                  padding: 14,
                  cursor: busy ? "default" : "pointer",
                  transition: "all 0.15s ease",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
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
                  {opt.is_recommended && <Badge tone="good">⭐ 推荐</Badge>}
                  {isSelected && (
                    <span
                      style={{
                        color: "var(--good)",
                        fontSize: 12,
                        marginLeft: "auto",
                        fontWeight: 600,
                      }}
                    >
                      ✓ 当前选中
                    </span>
                  )}
                </div>
                <OpeningCardBody option={opt} />
              </div>
            );
          })}
        </div>

        {problems.length > 0 && (
          <ul style={{ ...MUTED, color: "var(--warn)", margin: "12px 0 0 0", paddingLeft: 18 }}>
            {problems.map((p, i) => (
              <li key={`${p.field ?? "problem"}-${i}`}>{p.issue}</li>
            ))}
          </ul>
        )}

        {onChoose && (
          <div style={{ marginTop: 16, display: "flex", alignItems: "center", gap: 12 }}>
            <button
              className="primary"
              onClick={() => selectedOption && onChoose(selectedOption)}
              disabled={busy || !selectedOption}
              style={{ padding: "8px 24px", fontSize: 14 }}
            >
              {busy
                ? "正在生成故事圣经与初始状态..."
                : `就用方案 ${selectedOption?.option_id ?? "A"}，生成全书开局`}
            </button>
            <span style={MUTED}>
              选定后一次生成故事圣经骨架与 t=0 初始状态，之后可以继续修改。
            </span>
          </div>
        )}
      </div>
    </div>
  );
};
