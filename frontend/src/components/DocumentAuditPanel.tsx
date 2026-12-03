import { useState, type ReactNode } from "react";
import type { AuditReport, WarningFixResult } from "../types";
import { formatFieldPath, getFieldContent } from "../lib/fieldPath";

/**
 * 语义审计的结果区：硬冲突、软警告、一键修复的落账明细。
 *
 * 它原来长在 `DocumentVersionHeader` 的标题卡片下面，标题被删掉后留在这里：
 * 审计按钮跑完必须有个地方把结论摊开，否则「运行语义审计」就变成一个只转圈
 * 不给结果的动作。
 */
interface DocumentAuditPanelProps {
  auditReport?: AuditReport | null;
  /** 一键修掉当前审计的全部软警告（只改警告点名的字段，改完自动复审） */
  onFixWarnings?: () => void;
  /**
   * 应用审计给出的单条建议值（`suggested_value`）。
   * 审计只指出问题不够：作者还得自己把建议抄回字段里，抄漏一个字就白审一次。
   */
  onApplySuggestion?: (fieldPath: string, value: unknown) => void | Promise<void>;
  /** 正在应用的字段路径（按钮转圈用） */
  applyingPath?: string | null;
  isFixingWarnings?: boolean;
  warningFix?: WarningFixResult | null;
  /** 文档数据，用于解析字段路径的中文标签和 tooltip 内容 */
  data?: unknown;
}

function short(value: unknown, limit = 46): string {
  const text = typeof value === "string" ? value : JSON.stringify(value ?? null);
  if (!text) return "（空）";
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

/**
 * 可读的字段标签：加粗、可 hover、可点击。
 * hover 或点击时弹出该字段的实际内容（tooltip）。
 */
function FieldLabel({ fieldPaths, data }: { fieldPaths: string[]; data?: unknown }): ReactNode {
  const [showIndex, setShowIndex] = useState<number | null>(null);
  const labels = fieldPaths.map((p) => formatFieldPath(p, data));
  const contents = fieldPaths.map((p) => getFieldContent(p, data));
  return (
    <span>
      {labels.map((label, i) => (
        <span key={i} style={{ position: "relative", display: "inline-block" }}>
          {i > 0 && " 与 "}
          <strong
            style={{
              cursor: contents[i] ? "pointer" : "default",
              borderBottom: contents[i] ? "1px dotted #e3b341" : "none",
              color: "#e3b341",
            }}
            onMouseEnter={() => setShowIndex(i)}
            onMouseLeave={() => setShowIndex(null)}
            onClick={() => setShowIndex((v) => (v === i ? null : i))}
          >
            [{label}]
          </strong>
          {showIndex === i && contents[i] && (
            <span
              style={{
                position: "absolute",
                left: 0,
                top: "100%",
                zIndex: 30,
                marginTop: 4,
                width: "min(600px, 80vw)",
                padding: "10px 12px",
                backgroundColor: "#161b22",
                border: "1px solid #30363d",
                borderRadius: 8,
                boxShadow: "0 8px 24px rgba(0,0,0,0.6)",
              }}
            >
              <span
                style={{
                  display: "block",
                  fontSize: 11,
                  fontWeight: 600,
                  color: "#e3b341",
                  marginBottom: 4,
                  letterSpacing: 0.3,
                }}
              >
                {label}
              </span>
              <span
                style={{
                  display: "block",
                  fontSize: 12,
                  color: "#c9d1d9",
                  lineHeight: 1.7,
                  whiteSpace: "pre-wrap",
                }}
              >
                {contents[i]}
              </span>
            </span>
          )}
        </span>
      ))}
    </span>
  );
}

function FixResultBlock({ fix, data }: { fix: WarningFixResult; data?: unknown }): ReactNode {
  const fixes = fix.applied.filter((e) => e.kind === "fix");
  const cascades = fix.applied.filter((e) => e.kind === "cascade");
  return (
    <div
      style={{
        display: "grid",
        gap: 6,
      }}
    >
      <div style={{ color: "#3fb950", fontWeight: 600 }}>🪄 {fix.note}</div>

      {fix.blocking_after.length > 0 && (
        <div style={{ color: "#ff7b72" }}>
          ⛔ 复审出现 {fix.blocking_after.length} 处硬冲突，请人工确认：
          <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
            {fix.blocking_after.map((b, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={b.field_paths} data={data} /> {b.issue}
              </li>
            ))}
          </ul>
        </div>
      )}

      {fix.applied.length > 0 && (
        <details open={fix.applied.length <= 4}>
          <summary style={{ cursor: "pointer", color: "#e3b341" }}>
            已改动 {fixes.length} 个警告字段
            {cascades.length > 0 ? `，连带同步 ${cascades.length} 处` : ""}
          </summary>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "#8b949e" }}>
            {fix.applied.map((e, i) => (
              <li key={`${e.field_path}-${i}`} style={{ marginBottom: 2 }}>
                <FieldLabel fieldPaths={[e.field_path]} data={data} />
                {e.kind === "cascade" && (
                  <span style={{ color: "#58a6ff", marginLeft: 4 }}>
                    {e.auto ? "（镜像自动同步）" : "（连带）"}
                  </span>
                )}
                <div style={{ fontSize: 11 }}>
                  <span style={{ textDecoration: "line-through", opacity: 0.7 }}>
                    {short(e.old_value)}
                  </span>
                  {" → "}
                  <span style={{ color: "#3fb950" }}>{short(e.new_value)}</span>
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}

      {fix.unresolved.length > 0 && (
        <div style={{ color: "#d29922" }}>
          仍有 {fix.unresolved.length} 条警告没能自动修好，需要手动处理：
          <ul style={{ margin: "2px 0 0", paddingLeft: 18, color: "#8b949e" }}>
            {fix.unresolved.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </div>
      )}

      {fix.skipped.length > 0 && (
        <details>
          <summary style={{ cursor: "pointer", color: "#8b949e" }}>
            被拒绝的修改 {fix.skipped.length} 条（越界或改不动）
          </summary>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "#6e7681", fontSize: 11 }}>
            {fix.skipped.map((s, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={[s.field_path]} data={data} />：{s.reason}
              </li>
            ))}
          </ul>
        </details>
      )}

      {fix.remaining_references.length > 0 && (
        <details>
          <summary style={{ cursor: "pointer", color: "#8b949e" }}>
            旧名称仍在 {fix.remaining_references.length} 处出现（属于其他设定，未自动改）
          </summary>
          <div style={{ fontSize: 11, color: "#6e7681", marginTop: 4, lineHeight: 1.7 }}>
            这些位置可能指的是另一个实体（例如反派本来就叫这个名字），
            所以引擎只报告、不替换。请确认后再手动处理。
          </div>
          <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "#6e7681", fontSize: 11 }}>
            {fix.remaining_references.map((r, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={[r.field_path]} data={data} />：{short(r.snippet, 40)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

/**
 * 一条审计建议 + 应用按钮。
 *
 * 审计的价值全在 `suggested_value` 上：只把问题念一遍，作者还得自己把建议抄回
 * 字段里，抄漏一个字就白审一次。`null` 表示"该由作者拍板"，这时只显示问题本身。
 */
function SuggestionRow({
  fieldPath,
  suggestedValue,
  onApply,
  applying,
}: {
  fieldPath: string;
  suggestedValue: unknown;
  onApply?: (fieldPath: string, value: unknown) => void | Promise<void>;
  applying: boolean;
}): ReactNode {
  if (suggestedValue === null || suggestedValue === undefined) return null;
  return (
    <div
      style={{
        display: "flex",
        gap: 8,
        alignItems: "flex-start",
        marginTop: 3,
        flexWrap: "wrap",
      }}
    >
      <span style={{ color: "#8b949e" }}>建议：{short(suggestedValue, 70)}</span>
      {onApply && (
        <button
          type="button"
          disabled={applying}
          onClick={() => void onApply(fieldPath, suggestedValue)}
          title="把这条建议写进对应字段，然后自动复审一遍"
          style={{
            flex: "0 0 auto",
            fontSize: 11,
            padding: "1px 8px",
            borderRadius: 4,
            backgroundColor: "#21262d",
            color: applying ? "#6e7681" : "#58a6ff",
            border: "1px solid #30363d",
            cursor: applying ? "not-allowed" : "pointer",
          }}
        >
          {applying ? "应用中…" : "✓ 应用建议"}
        </button>
      )}
    </div>
  );
}

export function DocumentAuditPanel({
  auditReport,
  onFixWarnings,
  onApplySuggestion,
  applyingPath = null,
  isFixingWarnings = false,
  warningFix,
  data,
}: DocumentAuditPanelProps) {
  if (!auditReport && !warningFix) return null;

  return (
    <div style={{ display: "grid", gap: 6 }}>
      {auditReport?.phase === "skeleton" && (
        <div style={{ fontSize: 11, color: "#8b949e", lineHeight: 1.6 }}>
          本轮按<b>骨架</b>审计：外貌、声线、道具外观、揭示路径等扩写字段此刻本来就不该有内容，
          不计入阻断（补齐后终审会按全量再查一次）。
        </div>
      )}
      {auditReport && auditReport.blocking_conflicts.length > 0 && (
        <div
          style={{
            backgroundColor: "#da363318",
            border: "1px solid #da363344",
            borderRadius: 6,
            padding: "8px 12px",
            fontSize: 12,
            color: "#ff7b72",
            lineHeight: 1.6,
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: 2 }}>
            ⛔ 发现 {auditReport.blocking_conflicts.length} 处阻断性硬冲突（必须修复后才能确认进入下一步）：
          </div>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {auditReport.blocking_conflicts.map((b, i) => (
              <li key={i}>
                <FieldLabel fieldPaths={b.field_paths} data={data} /> {b.issue}
                <SuggestionRow
                  fieldPath={b.field_paths[0] || ""}
                  suggestedValue={b.suggested_value}
                  onApply={onApplySuggestion}
                  applying={applyingPath === (b.field_paths[0] || "")}
                />
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* 软警告与一键修复结果整合在一个块里：修复明细在上，剩余警告在下 */}
      {((auditReport && auditReport.warnings.length > 0) || warningFix) && (
        <div
          style={{
            backgroundColor: "#d2992218",
            border: "1px solid #d2992244",
            borderRadius: 6,
            padding: "8px 12px",
            fontSize: 12,
            color: "#e3b341",
            lineHeight: 1.6,
          }}
        >
          {/* 修复明细（applied / skipped / remaining_references / blocking_after） */}
          {warningFix && <FixResultBlock fix={warningFix} data={data} />}

          {/* 复审后的剩余警告 + 重试按钮 */}
          {auditReport && auditReport.warnings.length > 0 && (
            <div
              style={{
                marginTop: warningFix ? 8 : 0,
                borderTop: warningFix ? "1px dashed #d2992255" : "none",
                paddingTop: warningFix ? 8 : 0,
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                  marginBottom: 2,
                }}
              >
                <span style={{ fontWeight: 600, color: "#e3b341" }}>
                  💡 发现 {auditReport.warnings.length} 处软警告（建议参考微调，或在确认时选择忽略）：
                </span>
                {onFixWarnings && (
                  <button
                    type="button"
                    className="ghost"
                    disabled={isFixingWarnings}
                    onClick={onFixWarnings}
                    title="只改警告点名的字段；同一份数据的镜像副本会自动同步；改完立刻复审"
                    style={{
                      flex: "0 0 auto",
                      fontSize: 12,
                      color: isFixingWarnings ? "#6e7681" : "#e3b341",
                      border: "1px solid #d2992266",
                      borderRadius: 4,
                      padding: "4px 10px",
                      cursor: isFixingWarnings ? "not-allowed" : "pointer",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {isFixingWarnings ? "修复并复审中…（约 1 分钟）" : "🪄 一键修复全部警告"}
                  </button>
                )}
              </div>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {auditReport.warnings.map((w, i) => (
                  <li key={i}>
                    <FieldLabel fieldPaths={w.field_paths} data={data} /> {w.issue}
                    <SuggestionRow
                      fieldPath={w.field_paths[0] || ""}
                      suggestedValue={w.suggested_value}
                      onApply={onApplySuggestion}
                      applying={applyingPath === (w.field_paths[0] || "")}
                    />
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {auditReport &&
        auditReport.passed &&
        auditReport.blocking_conflicts.length === 0 &&
        auditReport.warnings.length === 0 && (
          <div
            style={{
              fontSize: 12,
              color: "#3fb950",
              padding: "4px 8px",
              display: "flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <span>✓ 双层一致性审计已通过，本设定与原文及上游完全自洽</span>
            {auditReport.cached && (
              <span style={{ color: "#6e7681", fontSize: 11 }}>（命中缓存）</span>
            )}
          </div>
        )}
    </div>
  );
}
