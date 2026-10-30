import React, { useEffect, useState } from "react";
import { api } from "../api";
import type { ForeshadowBoardData, ForeshadowItem } from "../types";
import { Badge } from "./ui";


interface ForeshadowBoardModalProps {
  isOpen: boolean;
  onClose: () => void;
  projectId: string;
}

export const ForeshadowBoardModal: React.FC<ForeshadowBoardModalProps> = ({
  isOpen,
  onClose,
  projectId,
}) => {
  const [data, setData] = useState<ForeshadowBoardData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("all");

  const loadData = async () => {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await api.getForeshadowBoard(projectId);
      setData(res);
    } catch (err: any) {
      setError(err?.message || "获取伏笔看板数据失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen && projectId) {
      loadData();
    }
  }, [isOpen, projectId]);

  if (!isOpen) return null;

  const filteredForeshadows = (data?.foreshadows || []).filter((f) => {
    if (statusFilter === "all") return true;
    if (statusFilter === "overdue") return f.is_overdue;
    return f.current_state === statusFilter;
  });

  const getStatusBadge = (state: ForeshadowItem["current_state"], isOverdue: boolean) => {
    if (isOverdue) return <Badge tone="bad">超期未回收</Badge>;
    switch (state) {
      case "planted":
        return <Badge tone="warn">埋设中</Badge>;
      case "partially_revealed":
        return <Badge tone="accent">部分揭露</Badge>;
      case "resolved":
        return <Badge tone="good">已回收</Badge>;
      case "broken":
        return <Badge tone="bad">已破除</Badge>;
      case "abandoned":
        return <Badge tone="neutral">已废弃</Badge>;
      default:
        return <Badge tone="neutral">{state}</Badge>;
    }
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
          backgroundColor: "#161b22",
          border: "1px solid #30363d",
          borderRadius: "12px",
          width: "900px",
          maxWidth: "96vw",
          maxHeight: "90vh",
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 20px 50px rgba(0, 0, 0, 0.6)",
          color: "#c9d1d9",
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: "16px 20px",
            borderBottom: "1px solid #30363d",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            background: "linear-gradient(90deg, #161b22, #1c2128)",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
            <span style={{ fontSize: "20px" }}>🕸️</span>
            <h2 style={{ margin: 0, fontSize: "17px", color: "#f0f6fc", fontWeight: 600 }}>
              伏笔与剧情线因果追踪看板
            </h2>
            {data && <span style={{ fontSize: "12px", color: "#8b949e" }}>当前第 {data.current_chapter_no} 章</span>}
          </div>
          <button
            onClick={onClose}
            style={{
              background: "none",
              border: "none",
              color: "#8b949e",
              fontSize: "20px",
              cursor: "pointer",
            }}
          >
            ✕
          </button>
        </div>

        {/* Content */}
        <div style={{ padding: "20px", overflowY: "auto", flex: 1, fontSize: "13px" }}>
          {loading && <div style={{ textAlign: "center", padding: "40px", color: "#8b949e" }}>正在加载伏笔数据...</div>}

          {error && (
            <div
              style={{
                backgroundColor: "#da363322",
                border: "1px solid #f85149",
                color: "#ff7b72",
                padding: "10px 14px",
                borderRadius: "6px",
                marginBottom: "16px",
              }}
            >
              {error}
            </div>
          )}

          {data && (
            <div>
              {/* Metrics Bar */}
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(5, 1fr)",
                  gap: "12px",
                  marginBottom: "16px",
                }}
              >
                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d", textAlign: "center" }}>
                  <div style={{ fontSize: "11px", color: "#8b949e" }}>伏笔总数</div>
                  <div style={{ fontSize: "20px", fontWeight: 700, color: "#f0f6fc", marginTop: "4px" }}>
                    {data.metrics.total_foreshadows}
                  </div>
                </div>
                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d", textAlign: "center" }}>
                  <div style={{ fontSize: "11px", color: "#8b949e" }}>埋设中</div>
                  <div style={{ fontSize: "20px", fontWeight: 700, color: "#e3b341", marginTop: "4px" }}>
                    {data.metrics.planted_count}
                  </div>
                </div>
                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d", textAlign: "center" }}>
                  <div style={{ fontSize: "11px", color: "#8b949e" }}>已回收</div>
                  <div style={{ fontSize: "20px", fontWeight: 700, color: "#7ee787", marginTop: "4px" }}>
                    {data.metrics.resolved_count}
                  </div>
                </div>
                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d", textAlign: "center" }}>
                  <div style={{ fontSize: "11px", color: "#8b949e" }}>回收率</div>
                  <div style={{ fontSize: "20px", fontWeight: 700, color: "#58a6ff", marginTop: "4px" }}>
                    {data.metrics.resolution_rate_percent}%
                  </div>
                </div>
                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d", textAlign: "center" }}>
                  <div style={{ fontSize: "11px", color: "#8b949e" }}>超期告警</div>
                  <div style={{ fontSize: "20px", fontWeight: 700, color: data.metrics.overdue_count > 0 ? "#f85149" : "#8b949e", marginTop: "4px" }}>
                    {data.metrics.overdue_count}
                  </div>
                </div>
              </div>

              {/* Overdue Warnings Banner */}
              {data.overdue_warnings.length > 0 && (
                <div
                  style={{
                    backgroundColor: "#da36331a",
                    border: "1px solid #f85149",
                    borderRadius: "8px",
                    padding: "12px 16px",
                    marginBottom: "16px",
                  }}
                >
                  <div style={{ fontWeight: 600, color: "#ff7b72", marginBottom: "4px", display: "flex", alignItems: "center", gap: "6px" }}>
                    <span>🚨</span> 存在超期未回收伏笔，请注意剧情填坑节奏！
                  </div>
                  <ul style={{ margin: "4px 0 0 16px", padding: 0, color: "#ff7b72", fontSize: "12px" }}>
                    {data.overdue_warnings.map((w, idx) => (
                      <li key={idx}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Filter Tabs */}
              <div style={{ display: "flex", gap: "8px", marginBottom: "14px" }}>
                {[
                  { id: "all", label: "全部伏笔" },
                  { id: "planted", label: "埋设中" },
                  { id: "partially_revealed", label: "部分揭示" },
                  { id: "resolved", label: "已解决/已回收" },
                  { id: "overdue", label: "超期未解" },
                ].map((tab) => (
                  <button
                    key={tab.id}
                    onClick={() => setStatusFilter(tab.id)}
                    style={{
                      padding: "6px 14px",
                      borderRadius: "6px",
                      backgroundColor: statusFilter === tab.id ? "#1f6feb" : "#21262d",
                      border: "1px solid",
                      borderColor: statusFilter === tab.id ? "#58a6ff" : "#30363d",
                      color: statusFilter === tab.id ? "#ffffff" : "#c9d1d9",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: statusFilter === tab.id ? 600 : 400,
                    }}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>

              {/* Foreshadow List */}
              <div style={{ display: "flex", flexDirection: "column", gap: "10px", marginBottom: "20px" }}>
                {filteredForeshadows.map((f) => (
                  <div
                    key={f.id}
                    style={{
                      backgroundColor: "#0d1117",
                      border: "1px solid",
                      borderColor: f.is_overdue ? "#f8514988" : "#30363d",
                      borderRadius: "8px",
                      padding: "12px 16px",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                    }}
                  >
                    <div style={{ flex: 1 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "4px" }}>
                        <span style={{ fontWeight: 600, color: "#f0f6fc", fontSize: "14px" }}>
                          {f.name || f.content}
                        </span>
                        {getStatusBadge(f.current_state, f.is_overdue)}
                        {f.thread_name && <Badge tone="neutral">{f.thread_name}</Badge>}
                      </div>
                      <div style={{ fontSize: "12px", color: "#8b949e" }}>
                        埋设章节：第 {f.planted_chapter} 章 ｜ 原定揭秘章节：第 {f.reveal_target_chapter} 章
                        {f.resolved_chapter && ` ｜ 实际回收：第 ${f.resolved_chapter} 章`}
                        {" ｜ 重要度：" + "⭐".repeat(f.significance || 3)}
                      </div>
                    </div>
                  </div>
                ))}

                {filteredForeshadows.length === 0 && (
                  <div style={{ textAlign: "center", padding: "30px", color: "#8b949e" }}>
                    没有符合筛选条件的伏笔记录
                  </div>
                )}
              </div>

              {/* Truth Fragments (World Secrets) */}
              {data.truth_fragments.length > 0 && (
                <div>
                  <h4 style={{ margin: "0 0 10px 0", color: "#f0f6fc", fontSize: "14px" }}>
                    🔮 世界底层暗线真相（Truth Fragments）
                  </h4>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr", gap: "8px" }}>
                    {data.truth_fragments.map((tf) => (
                      <div
                        key={tf.id}
                        style={{
                          backgroundColor: "#0d1117",
                          border: "1px solid #30363d",
                          borderRadius: "6px",
                          padding: "10px 14px",
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                        }}
                      >
                        <div style={{ fontSize: "12px", color: "#c9d1d9" }}>
                          <span style={{ color: "#d2a8ff", fontWeight: 600, marginRight: "8px" }}>
                            碎片 #{tf.seq}
                          </span>
                          {tf.content}
                        </div>
                        <Badge tone={tf.is_revealed ? "good" : "neutral"}>
                          {tf.is_revealed ? `第 ${tf.revealed_chapter} 章已揭露` : "潜伏未揭开"}
                        </Badge>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div
          style={{
            padding: "14px 20px",
            borderTop: "1px solid #30363d",
            display: "flex",
            justifyContent: "flex-end",
            backgroundColor: "#0d1117",
          }}
        >
          <button className="primary" onClick={onClose} style={{ padding: "8px 20px" }}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
};
