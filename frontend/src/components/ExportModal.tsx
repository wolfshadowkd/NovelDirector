import React, { useEffect, useState } from "react";
import { api } from "../api";
import type { ExportPreviewData } from "../types";
import { Badge, Notice } from "./ui";


interface ExportModalProps {
  isOpen: boolean;
  onClose: () => void;
  projectId: string;
}

export const ExportModal: React.FC<ExportModalProps> = ({ isOpen, onClose, projectId }) => {
  const [format, setFormat] = useState<"txt" | "markdown">("txt");
  const [data, setData] = useState<ExportPreviewData | null>(null);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadPreview = async () => {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await api.getExportPreview(projectId);
      setData(res);
    } catch (err: any) {
      setError(err?.message || "获取小说排版预览失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen && projectId) {
      loadPreview();
    }
  }, [isOpen, projectId]);

  if (!isOpen) return null;

  const handleCopy = () => {
    if (!data?.content) return;
    navigator.clipboard.writeText(data.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleDownload = () => {
    const downloadUrl = `/api/projects/${projectId}/export/download?format=${format}`;
    const a = document.createElement("a");
    a.href = downloadUrl;
    a.download = `${data?.title || "novel"}.${format === "markdown" ? "md" : "txt"}`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  };

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        backgroundColor: "rgba(0, 0, 0, 0.75)",
        backdropFilter: "blur(4px)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
        padding: "20px",
      }}
    >
      <div
        style={{
          backgroundColor: "var(--panel)",
          border: "1px solid var(--line)",
          borderRadius: "12px",
          width: "880px",
          maxWidth: "96vw",
          maxHeight: "90vh",
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 20px 50px rgba(0, 0, 0, 0.6)",
          color: "var(--text)",
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: "16px 20px",
            borderBottom: "1px solid var(--line)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            background: "linear-gradient(90deg, var(--panel), var(--panel-2))",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
            <span style={{ fontSize: "20px" }}>📥</span>
            <h2 style={{ margin: 0, fontSize: "17px", color: "var(--text)", fontWeight: 600 }}>
              全书格式化排版与导出交付 (Novel Export)
            </h2>
            <Badge tone="good">网文出版排版规范</Badge>
          </div>
          <button
            onClick={onClose}
            style={{
              background: "none",
              border: "none",
              color: "var(--muted)",
              fontSize: "20px",
              cursor: "pointer",
            }}
          >
            ✕
          </button>
        </div>

        {/* Content */}
        <div style={{ padding: "20px", overflowY: "auto", flex: 1, fontSize: "13px" }}>
          {loading && <div style={{ textAlign: "center", padding: "40px", color: "var(--muted)" }}>正在排版并生成小说文本...</div>}

          {error && (
            <Notice
              tone="bad"
              key={error}
              icon="⚠"
              style={{ marginBottom: 16 }}
              onDismiss={() => setError(null)}
            >
              {error}
            </Notice>
          )}

          {data && (
            <div>
              {/* Meta stats banner */}
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  backgroundColor: "var(--bg)",
                  padding: "12px 18px",
                  borderRadius: "8px",
                  border: "1px solid var(--line)",
                  marginBottom: "16px",
                }}
              >
                <div>
                  <div style={{ fontSize: "16px", fontWeight: 600, color: "var(--text)", marginBottom: "4px" }}>
                    《{data.title}》
                  </div>
                  <div style={{ fontSize: "12px", color: "var(--muted)" }}>
                    全书共 {data.chapter_count} 个章节 ｜ 当前总字数：约 {data.total_words} 字
                  </div>
                </div>

                {/* Format switcher */}
                <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                  <span style={{ color: "var(--muted)", fontSize: "12px" }}>格式：</span>
                  <button
                    onClick={() => setFormat("txt")}
                    style={{
                      padding: "6px 12px",
                      borderRadius: "6px",
                      backgroundColor: format === "txt" ? "var(--accent)" : "var(--panel-2)",
                      border: "1px solid",
                      borderColor: format === "txt" ? "var(--accent)" : "var(--line)",
                      color: format === "txt" ? "var(--on-accent)" : "var(--text)",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: format === "txt" ? 600 : 400,
                    }}
                  >
                    纯文本 TXT (首行缩进两全角空格)
                  </button>
                  <button
                    onClick={() => setFormat("markdown")}
                    style={{
                      padding: "6px 12px",
                      borderRadius: "6px",
                      backgroundColor: format === "markdown" ? "var(--accent)" : "var(--panel-2)",
                      border: "1px solid",
                      borderColor: format === "markdown" ? "var(--accent)" : "var(--line)",
                      color: format === "markdown" ? "var(--on-accent)" : "var(--text)",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: format === "markdown" ? 600 : 400,
                    }}
                  >
                    Markdown (.md)
                  </button>
                </div>
              </div>

              {/* Text Preview Window */}
              <div style={{ marginBottom: "16px" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "8px" }}>
                  <span style={{ color: "var(--muted)", fontSize: "12px" }}>
                    排版预览（自动根据网络小说平台规范分卷分章排版）：
                  </span>
                  <button
                    onClick={handleCopy}
                    style={{
                      background: "none",
                      border: "1px solid var(--line)",
                      color: copied ? "var(--good)" : "var(--accent)",
                      padding: "4px 10px",
                      borderRadius: "4px",
                      cursor: "pointer",
                      fontSize: "12px",
                    }}
                  >
                    {copied ? "✓ 已复制到剪贴板" : "📋 复制全文"}
                  </button>
                </div>
                <pre
                  style={{
                    backgroundColor: "var(--bg)",
                    border: "1px solid var(--line)",
                    borderRadius: "8px",
                    padding: "16px",
                    maxHeight: "360px",
                    overflowY: "auto",
                    color: "var(--text)",
                    fontSize: "13px",
                    lineHeight: 1.6,
                    whiteSpace: "pre-wrap",
                    fontFamily: "monospace",
                    margin: 0,
                  }}
                >
                  {data.content}
                </pre>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div
          style={{
            padding: "14px 20px",
            borderTop: "1px solid var(--line)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            backgroundColor: "var(--bg)",
          }}
        >
          <div style={{ color: "var(--muted)", fontSize: "12px" }}>
            支持一键直发起点、番茄小说等作家后台
          </div>
          <div style={{ display: "flex", gap: "10px" }}>
            <button className="ghost" onClick={onClose} style={{ padding: "8px 16px" }}>
              关闭
            </button>
            <button
              className="primary"
              onClick={handleDownload}
              disabled={loading || !data}
              style={{
                padding: "8px 20px",
                backgroundColor: "var(--good)",
                borderColor: "var(--good)",
                fontWeight: 600,
              }}
            >
              💾 下载 .{format === "markdown" ? "md" : "txt"} 文件
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
