import React from "react";
import type {
  AuditReport,
  DocType,
  DocumentVersionEnvelope,
  ProjectDocPointer,
  WarningFixResult,
} from "../types";
import { Badge } from "./ui";

interface DocumentVersionHeaderProps {
  docTitle: string;
  docSubtitle?: string;
  docType: DocType;
  pointer?: ProjectDocPointer | null;
  envelope?: DocumentVersionEnvelope | null;
  auditReport?: AuditReport | null;
  onRunAudit?: () => void;
  onDiscardDraft?: () => void;
  onRegenerate?: () => void;
  /** 一键修掉当前审计的全部软警告（只改警告点名的字段，改完自动复审） */
  onFixWarnings?: () => void;
  isFixingWarnings?: boolean;
  warningFix?: WarningFixResult | null;
  isAuditing?: boolean;
  isRegenerating?: boolean;
}

function short(value: unknown, limit = 46): string {
  const text = typeof value === "string" ? value : JSON.stringify(value ?? null);
  if (!text) return "（空）";
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

const FixResultBlock: React.FC<{ fix: WarningFixResult }> = ({ fix }) => {
  const fixes = fix.applied.filter((e) => e.kind === "fix");
  const cascades = fix.applied.filter((e) => e.kind === "cascade");
  return (
    <div
      style={{
        marginTop: 8,
        borderTop: "1px dashed #d2992255",
        paddingTop: 8,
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
                <strong>[{b.field_path}]</strong> {b.issue}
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
                <strong style={{ color: "#c9d1d9" }}>{e.field_path}</strong>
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
                <strong>{s.field_path}</strong>：{s.reason}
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
                <strong>{r.field_path}</strong>：{short(r.snippet, 40)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
};

export const DocumentVersionHeader: React.FC<DocumentVersionHeaderProps> = ({
  docTitle,
  docSubtitle,
  docType: _docType,
  pointer,
  envelope,
  auditReport,
  onRunAudit,
  onDiscardDraft,
  onRegenerate,
  onFixWarnings,
  isFixingWarnings = false,
  warningFix,
  isAuditing = false,
  isRegenerating = false,
}) => {
  const isOutdated = envelope?.lifecycle_status === "outdated";
  const hasDraftFork =
    pointer &&
    pointer.confirmed_version !== null &&
    pointer.confirmed_version !== undefined &&
    pointer.working_version !== pointer.confirmed_version;

  return (
    <div style={{ marginBottom: 16 }}>
      {/* 顶部标题与版本栏 */}
      <div
        style={{
          backgroundColor: "#161b22",
          border: "1px solid #30363d",
          borderRadius: 8,
          padding: "12px 16px",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 12,
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 4 }}>
            <span style={{ fontSize: 15, fontWeight: 600, color: "#f0f6fc" }}>
              {docTitle}
            </span>

            {pointer && (
              <>
                {hasDraftFork ? (
                  <Badge tone="accent">
                    草稿 v{pointer.working_version}（当前生效基线：v{pointer.confirmed_version}）
                  </Badge>
                ) : pointer.confirmed_version ? (
                  <Badge tone="good">已确认 v{pointer.confirmed_version}</Badge>
                ) : (
                  <Badge tone="accent">草稿 v{pointer.working_version}（未确认）</Badge>
                )}
              </>
            )}

            {isOutdated && (
              <span title={envelope?.outdated_reason || "上游设定已更新"}>
                <Badge tone="bad">⚠️ 上游已变更 · 待同步</Badge>
              </span>
            )}
          </div>

          {docSubtitle && (
            <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.5 }}>
              {docSubtitle}
            </div>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          {onRegenerate && (
            <button
              type="button"
              className="ghost"
              disabled={isRegenerating}
              onClick={onRegenerate}
              style={{
                fontSize: 12,
                color: "#d2a8ff",
                border: "1px solid #8957e544",
                borderRadius: 4,
                padding: "4px 10px",
                cursor: isRegenerating ? "not-allowed" : "pointer",
              }}
            >
              {isRegenerating ? "重新生成中..." : "🔄 重新生成"}
            </button>
          )}

          {hasDraftFork && onDiscardDraft && (
            <button
              type="button"
              className="ghost"
              onClick={onDiscardDraft}
              style={{
                fontSize: 12,
                color: "#ff7b72",
                border: "1px solid #da363344",
                borderRadius: 4,
                padding: "4px 10px",
              }}
            >
              放弃本次草稿，还原至 v{pointer?.confirmed_version}
            </button>
          )}

          {onRunAudit && (
            <button
              type="button"
              className="ghost"
              disabled={isAuditing}
              onClick={onRunAudit}
              style={{
                fontSize: 12,
                color: "#58a6ff",
                border: "1px solid #30363d",
                borderRadius: 4,
                padding: "4px 10px",
              }}
            >
              {isAuditing ? "审计中..." : "🔍 运行语义审计"}
            </button>
          )}
        </div>
      </div>

      {/* 审计结果柔和提示条 */}
      {auditReport && (
        <div style={{ marginTop: 8, display: "grid", gap: 6 }}>
          {auditReport.blocking_conflicts.length > 0 && (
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
                    <strong>[{b.field_path}]</strong> {b.issue}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {auditReport.warnings.length > 0 && (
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
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                  marginBottom: 2,
                }}
              >
                <span style={{ fontWeight: 600 }}>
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
                    <strong>[{w.field_path}]</strong> {w.issue}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* 一键修复的结果单独一块：修好之后警告可能清零，这块不能跟着消失 */}
          {warningFix && (
            <div
              style={{
                backgroundColor: "#3fb95012",
                border: "1px solid #3fb95044",
                borderRadius: 6,
                padding: "8px 12px",
                fontSize: 12,
                color: "#c9d1d9",
                lineHeight: 1.6,
              }}
            >
              <FixResultBlock fix={warningFix} />
            </div>
          )}

          {auditReport.passed &&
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
      )}
    </div>
  );
};
