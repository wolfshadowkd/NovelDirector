import React from "react";
import type { AuditReport, DocType, DocumentVersionEnvelope, ProjectDocPointer } from "../types";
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
  isAuditing?: boolean;
  isRegenerating?: boolean;
}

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
              <div style={{ fontWeight: 600, marginBottom: 2 }}>
                💡 发现 {auditReport.warnings.length} 处软警告（建议参考微调，或在确认时选择忽略）：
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
