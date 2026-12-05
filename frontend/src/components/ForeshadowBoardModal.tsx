import React, { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { ForeshadowBoardData, ForeshadowItem } from "../types";
import { Badge, Spinner } from "./ui";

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
  const [threadFilter, setThreadFilter] = useState<string>("all");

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

  const filteredForeshadows = useMemo(() => {
    if (!data?.foreshadows) return [];
    return data.foreshadows.filter((f) => {
      // 状态过滤
      if (statusFilter === "overdue" && !f.is_overdue) return false;
      if (statusFilter !== "all" && statusFilter !== "overdue" && f.current_state !== statusFilter) {
        return false;
      }
      // 剧情线过滤
      if (threadFilter !== "all" && f.thread_id !== threadFilter) {
        return false;
      }
      return true;
    });
  }, [data?.foreshadows, statusFilter, threadFilter]);

  if (!isOpen) return null;

  const getStatusBadge = (state: ForeshadowItem["current_state"], isOverdue: boolean) => {
    if (isOverdue) return <Badge tone="bad">🚨 超期未回收</Badge>;
    switch (state) {
      case "planted":
        return <Badge tone="warn">🌱 埋设推进中</Badge>;
      case "partially_revealed":
        return <Badge tone="accent">🔍 部分揭示</Badge>;
      case "resolved":
        return <Badge tone="good">✅ 已闭环回收</Badge>;
      case "broken":
        return <Badge tone="bad">❌ 已破除</Badge>;
      case "abandoned":
        return <Badge tone="neutral">弃用</Badge>;
      default:
        return <Badge tone="neutral">{state}</Badge>;
    }
  };

  // 计算伏笔在全书章节中的生命周期百分比
  const calculateLifecycle = (f: ForeshadowItem, currentChapter: number) => {
    const planted = Math.max(1, f.planted_chapter || 1);
    const target = Math.max(planted + 1, f.reveal_target_chapter || planted + 3);
    const current = Math.max(planted, currentChapter);

    const totalSpan = Math.max(1, target - planted);
    const currentProgress = Math.min(100, Math.max(0, ((current - planted) / totalSpan) * 100));

    return {
      planted,
      target,
      current,
      currentProgress,
      isResolved: f.current_state === "resolved",
      isOverdue: f.is_overdue || (current > target && f.current_state !== "resolved"),
    };
  };

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        backgroundColor: "rgba(5, 8, 14, 0.85)",
        backdropFilter: "blur(6px)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
        padding: "20px",
      }}
    >
      <div
        style={{
          backgroundColor: "#10151f",
          border: "1px solid #283344",
          borderRadius: "14px",
          width: "min(1480px, 96vw)",
          height: "min(920px, 92vh)",
          display: "flex",
          flexDirection: "column",
          boxShadow: "0 24px 64px rgba(0, 0, 0, 0.8), 0 0 0 1px rgba(255, 255, 255, 0.04)",
          color: "var(--text)",
          overflow: "hidden",
        }}
      >
        {/* ==================== 顶部标题栏 (Header) ==================== */}
        <div
          style={{
            padding: "16px 24px",
            borderBottom: "1px solid #222b38",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            background: "linear-gradient(90deg, #131924, #192130)",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
            <span style={{ fontSize: "22px" }}>🕸️</span>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                <h2 style={{ margin: 0, fontSize: "18px", color: "var(--text)", fontWeight: 700 }}>
                  伏笔与剧情线因果追踪看板
                </h2>
                {data && (
                  <>
                    <Badge tone="accent">当前第 {data.current_chapter_no} 章</Badge>
                    <span style={{ fontSize: "12px", color: "var(--muted)" }}>作品：《{data.title}》</span>
                  </>
                )}
              </div>
              <div style={{ fontSize: "12px", color: "var(--muted)", marginTop: "2px" }}>
                全书暗线伏笔埋设与回收生命周期、剧情线履约窗口及世界底层真相因果全景
              </div>
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
            <button
              onClick={loadData}
              disabled={loading}
              className="ghost small"
              style={{ display: "flex", alignItems: "center", gap: "6px" }}
              title="重新拉取最新伏笔看板数据"
            >
              {loading ? <Spinner label="刷新中…" /> : "🔄 刷新"}
            </button>
            <button
              onClick={onClose}
              style={{
                background: "none",
                border: "none",
                color: "var(--muted)",
                fontSize: "22px",
                cursor: "pointer",
                padding: "4px 8px",
                lineHeight: 1,
              }}
              title="关闭看板"
            >
              ✕
            </button>
          </div>
        </div>

        {/* ==================== 主内容区 (Main Body) ==================== */}
        <div style={{ display: "flex", flexDirection: "column", flex: 1, overflow: "hidden", padding: "16px 24px" }}>
          {loading && !data && (
            <div style={{ textAlign: "center", padding: "80px 20px" }}>
              <Spinner label="正在加载全书伏笔与剧情线因果看板数据…" />
            </div>
          )}

          {error && (
            <div
              style={{
                backgroundColor: "rgba(218, 54, 51, 0.15)",
                border: "1px solid var(--bad)",
                color: "var(--bad)",
                padding: "12px 16px",
                borderRadius: "8px",
                marginBottom: "16px",
              }}
            >
              ⚠️ {error}
            </div>
          )}

          {data && (
            <>
              {/* 指标条 (KPI Metrics Bar) */}
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(5, 1fr)",
                  gap: "14px",
                  marginBottom: "16px",
                }}
              >
                <div style={{ backgroundColor: "var(--panel)", padding: "12px 16px", borderRadius: "10px", border: "1px solid var(--line)" }}>
                  <div style={{ fontSize: "11px", color: "var(--muted)", fontWeight: 600 }}>伏笔总数</div>
                  <div style={{ fontSize: "22px", fontWeight: 700, color: "var(--text)", marginTop: "4px" }}>
                    {data.metrics.total_foreshadows} <span style={{ fontSize: "12px", color: "var(--muted)", fontWeight: 400 }}>条</span>
                  </div>
                </div>
                <div style={{ backgroundColor: "var(--panel)", padding: "12px 16px", borderRadius: "10px", border: "1px solid var(--line)" }}>
                  <div style={{ fontSize: "11px", color: "var(--warn)", fontWeight: 600 }}>埋设推进中</div>
                  <div style={{ fontSize: "22px", fontWeight: 700, color: "var(--warn)", marginTop: "4px" }}>
                    {data.metrics.planted_count} <span style={{ fontSize: "12px", color: "var(--muted)", fontWeight: 400 }}>条</span>
                  </div>
                </div>
                <div style={{ backgroundColor: "var(--panel)", padding: "12px 16px", borderRadius: "10px", border: "1px solid var(--line)" }}>
                  <div style={{ fontSize: "11px", color: "var(--good)", fontWeight: 600 }}>已闭环回收</div>
                  <div style={{ fontSize: "22px", fontWeight: 700, color: "var(--good)", marginTop: "4px" }}>
                    {data.metrics.resolved_count} <span style={{ fontSize: "12px", color: "var(--muted)", fontWeight: 400 }}>条</span>
                  </div>
                </div>
                <div style={{ backgroundColor: "var(--panel)", padding: "12px 16px", borderRadius: "10px", border: "1px solid var(--line)" }}>
                  <div style={{ fontSize: "11px", color: "var(--accent)", fontWeight: 600 }}>全书回收履约率</div>
                  <div style={{ fontSize: "22px", fontWeight: 700, color: "var(--accent)", marginTop: "4px" }}>
                    {data.metrics.resolution_rate_percent}%
                  </div>
                </div>
                <div
                  style={{
                    backgroundColor: data.metrics.overdue_count > 0 ? "rgba(217, 124, 109, 0.12)" : "var(--panel)",
                    padding: "12px 16px",
                    borderRadius: "10px",
                    border: `1px solid ${data.metrics.overdue_count > 0 ? "var(--bad)" : "var(--line)"}`,
                  }}
                >
                  <div style={{ fontSize: "11px", color: data.metrics.overdue_count > 0 ? "var(--bad)" : "var(--muted)", fontWeight: 600 }}>
                    超期未回收告警
                  </div>
                  <div
                    style={{
                      fontSize: "22px",
                      fontWeight: 700,
                      color: data.metrics.overdue_count > 0 ? "var(--bad)" : "var(--muted)",
                      marginTop: "4px",
                    }}
                  >
                    {data.metrics.overdue_count} <span style={{ fontSize: "12px", fontWeight: 400 }}>项</span>
                  </div>
                </div>
              </div>

              {/* 超期告警条 (Overdue Warnings Banner) */}
              {data.overdue_warnings.length > 0 && (
                <div
                  style={{
                    backgroundColor: "rgba(217, 124, 109, 0.12)",
                    border: "1px solid var(--bad)",
                    borderRadius: "8px",
                    padding: "10px 16px",
                    marginBottom: "14px",
                    display: "flex",
                    alignItems: "center",
                    gap: "12px",
                  }}
                >
                  <span style={{ fontSize: "18px" }}>🚨</span>
                  <div style={{ flex: 1, fontSize: "13px", color: "var(--bad)" }}>
                    <b>剧情填坑节奏提醒：</b>
                    {data.overdue_warnings.join("；")}
                  </div>
                </div>
              )}

              {/* 宽屏双栏布局 (Grid: Left 68% + Right 32%) */}
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 400px",
                  gap: "20px",
                  flex: 1,
                  overflow: "hidden",
                }}
              >
                {/* ----------------- 左主栏：伏笔生命周期因果看板 ----------------- */}
                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    backgroundColor: "var(--bg-soft)",
                    borderRadius: "10px",
                    border: "1px solid var(--line)",
                    overflow: "hidden",
                  }}
                >
                  {/* 筛选与控制栏 */}
                  <div
                    style={{
                      padding: "12px 18px",
                      borderBottom: "1px solid var(--line)",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      backgroundColor: "var(--panel)",
                    }}
                  >
                    <div style={{ display: "flex", gap: "8px" }}>
                      {[
                        { id: "all", label: "全部伏笔" },
                        { id: "planted", label: "埋设中" },
                        { id: "partially_revealed", label: "部分揭示" },
                        { id: "resolved", label: "已回收" },
                        { id: "overdue", label: "超期未解" },
                      ].map((tab) => (
                        <button
                          key={tab.id}
                          onClick={() => setStatusFilter(tab.id)}
                          style={{
                            padding: "5px 12px",
                            borderRadius: "6px",
                            backgroundColor: statusFilter === tab.id ? "var(--accent)" : "var(--panel-2)",
                            border: "1px solid",
                            borderColor: statusFilter === tab.id ? "var(--accent)" : "var(--line)",
                            color: statusFilter === tab.id ? "var(--on-accent)" : "var(--text)",
                            cursor: "pointer",
                            fontSize: "12px",
                            fontWeight: statusFilter === tab.id ? 600 : 400,
                            transition: "all 0.15s ease",
                          }}
                        >
                          {tab.label}
                        </button>
                      ))}
                    </div>

                    <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                      {data.threads.length > 0 && (
                        <select
                          value={threadFilter}
                          onChange={(e) => setThreadFilter(e.target.value)}
                          style={{
                            backgroundColor: "#10151f",
                            color: "var(--text)",
                            border: "1px solid var(--line)",
                            borderRadius: "6px",
                            padding: "4px 8px",
                            fontSize: "12px",
                          }}
                        >
                          <option value="all">全部剧情线 ({data.foreshadows.length})</option>
                          {data.threads.map((t) => (
                            <option key={t.id} value={t.id}>
                              {t.name} ({t.thread_type === "main" ? "主线" : "支线"})
                            </option>
                          ))}
                        </select>
                      )}
                      <span className="muted small">共 {filteredForeshadows.length} 条</span>
                    </div>
                  </div>

                  {/* 伏笔卡片滚动列表 */}
                  <div
                    style={{
                      padding: "16px 18px",
                      overflowY: "auto",
                      flex: 1,
                      display: "flex",
                      flexDirection: "column",
                      gap: "12px",
                    }}
                  >
                    {filteredForeshadows.map((f) => {
                      const lc = calculateLifecycle(f, data.current_chapter_no);
                      return (
                        <div
                          key={f.id}
                          style={{
                            backgroundColor: "var(--panel)",
                            border: "1px solid",
                            borderColor: f.is_overdue ? "rgba(217, 124, 109, 0.6)" : "var(--panel-2)",
                            borderRadius: "8px",
                            padding: "14px 16px",
                            boxShadow: "0 2px 6px rgba(0, 0, 0, 0.2)",
                          }}
                        >
                          {/* 卡片顶部：标题、状态与剧情线 */}
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: "8px" }}>
                            <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                              <span style={{ fontWeight: 600, color: "var(--text)", fontSize: "14px" }}>
                                {f.name || f.content}
                              </span>
                              {getStatusBadge(f.current_state, f.is_overdue)}
                              {f.thread_name && (
                                <span style={{ fontSize: "11px", background: "rgba(201, 169, 107, 0.15)", color: "var(--accent)", border: "1px solid rgba(201, 169, 107, 0.3)", padding: "2px 6px", borderRadius: "4px" }}>
                                  🧵 {f.thread_name}
                                </span>
                              )}
                            </div>
                            <div style={{ fontSize: "12px", color: "var(--warn)", letterSpacing: "1px" }}>
                              {"⭐".repeat(Math.min(5, Math.max(1, f.significance || 3)))}
                            </div>
                          </div>

                          {/* 伏笔详细内容（若有且不与标题完全重复） */}
                          {f.content && f.name && f.content !== f.name && (
                            <p style={{ margin: "0 0 10px 0", fontSize: "12px", color: "var(--muted)", lineHeight: 1.5 }}>
                              {f.content}
                            </p>
                          )}

                          {/* 可视化生命周期轨道 (Lifecycle Track) */}
                          <div
                            style={{
                              backgroundColor: "var(--bg)",
                              borderRadius: "6px",
                              padding: "10px 12px",
                              marginTop: "8px",
                              border: "1px solid #1f2735",
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "11px", color: "var(--muted)", marginBottom: "6px" }}>
                              <span>🌱 埋设：第 <b>{lc.planted}</b> 章</span>
                              <span>
                                {lc.isResolved ? (
                                  <b style={{ color: "var(--good)" }}>✅ 第 {f.resolved_chapter || lc.target} 章已回收</b>
                                ) : lc.isOverdue ? (
                                  <b style={{ color: "var(--bad)" }}>🚨 预定第 {lc.target} 章回收（已逾期 {lc.current - lc.target} 章）</b>
                                ) : (
                                  <span>🎯 预定回收：第 <b>{lc.target}</b> 章</span>
                                )}
                              </span>
                            </div>

                            {/* 轨道进度条 */}
                            <div style={{ height: "6px", backgroundColor: "#212836", borderRadius: "3px", overflow: "hidden", position: "relative" }}>
                              <div
                                style={{
                                  height: "100%",
                                  width: `${lc.isResolved ? 100 : lc.currentProgress}%`,
                                  backgroundColor: lc.isResolved
                                    ? "var(--good)"
                                    : lc.isOverdue
                                    ? "var(--bad)"
                                    : "var(--accent)",
                                  borderRadius: "3px",
                                  transition: "width 0.3s ease",
                                }}
                              />
                            </div>

                            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "10px", color: "var(--muted)", marginTop: "4px" }}>
                              <span>起点</span>
                              <span>当前全书处于第 {data.current_chapter_no} 章</span>
                              <span>终局预期</span>
                            </div>
                          </div>
                        </div>
                      );
                    })}

                    {filteredForeshadows.length === 0 && (
                      <div style={{ textAlign: "center", padding: "60px 20px", color: "var(--muted)" }}>
                        <div style={{ fontSize: "28px", marginBottom: "8px" }}>📭</div>
                        <div>没有符合筛选条件的伏笔记录</div>
                      </div>
                    )}
                  </div>
                </div>

                {/* ----------------- 右侧栏：全书剧情线与底层真相 ----------------- */}
                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: "16px",
                    overflowY: "auto",
                  }}
                >
                  {/* 卡片 1: 全书剧情线脉络 (Plot Threads) */}
                  <div
                    style={{
                      backgroundColor: "var(--bg-soft)",
                      borderRadius: "10px",
                      border: "1px solid var(--line)",
                      padding: "16px",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "12px" }}>
                      <span style={{ fontSize: "16px" }}>🧵</span>
                      <h4 style={{ margin: 0, fontSize: "14px", color: "var(--text)", fontWeight: 600 }}>
                        全书剧情线约束 ({data.threads.length})
                      </h4>
                    </div>

                    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                      {data.threads.map((t) => (
                        <div
                          key={t.id}
                          style={{
                            backgroundColor: "var(--panel)",
                            border: "1px solid var(--panel-2)",
                            borderRadius: "6px",
                            padding: "10px 12px",
                            fontSize: "12px",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "4px" }}>
                            <b style={{ color: "var(--text)" }}>{t.name}</b>
                            <Badge tone={t.thread_type === "main" ? "accent" : "neutral"}>
                              {t.thread_type === "main" ? "主线" : "支线"}
                            </Badge>
                          </div>
                          <div style={{ color: "var(--muted)", fontSize: "11px" }}>
                            承诺兑现：第 <b>{t.promised_payoff_chapter}</b> 章
                            <span style={{ marginLeft: "8px" }}>状态：{t.status === "active" ? "进行中" : t.status}</span>
                          </div>
                        </div>
                      ))}

                      {data.threads.length === 0 && (
                        <div className="muted small" style={{ textAlign: "center", padding: "16px" }}>
                          暂无独立剧情线定义
                        </div>
                      )}
                    </div>
                  </div>

                  {/* 卡片 2: 世界底层暗线真相 (Truth Fragments) */}
                  <div
                    style={{
                      backgroundColor: "var(--bg-soft)",
                      borderRadius: "10px",
                      border: "1px solid var(--line)",
                      padding: "16px",
                      flex: 1,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "12px" }}>
                      <span style={{ fontSize: "16px" }}>🔮</span>
                      <h4 style={{ margin: 0, fontSize: "14px", color: "var(--text)", fontWeight: 600 }}>
                        世界底层暗线真相碎片 ({data.truth_fragments.length})
                      </h4>
                    </div>

                    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                      {data.truth_fragments.map((tf) => (
                        <div
                          key={tf.id}
                          style={{
                            backgroundColor: "var(--panel)",
                            border: "1px solid",
                            borderColor: tf.is_revealed ? "rgba(116, 191, 156, 0.4)" : "var(--panel-2)",
                            borderRadius: "6px",
                            padding: "10px 12px",
                            fontSize: "12px",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "6px" }}>
                            <span style={{ color: "var(--accent)", fontWeight: 600, fontSize: "11px" }}>
                              碎片 #{tf.seq}
                            </span>
                            <Badge tone={tf.is_revealed ? "good" : "neutral"}>
                              {tf.is_revealed ? `第 ${tf.revealed_chapter} 章已揭露` : "🔒 潜伏中"}
                            </Badge>
                          </div>
                          <div style={{ color: "var(--text)", lineHeight: 1.5, fontSize: "12px" }}>
                            {tf.content}
                          </div>
                        </div>
                      ))}

                      {data.truth_fragments.length === 0 && (
                        <div className="muted small" style={{ textAlign: "center", padding: "16px" }}>
                          暂无底层暗线真相碎片
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            </>
          )}
        </div>

        {/* ==================== 底部操作栏 (Footer) ==================== */}
        <div
          style={{
            padding: "12px 24px",
            borderTop: "1px solid #222b38",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            backgroundColor: "var(--bg)",
          }}
        >
          <div style={{ fontSize: "12px", color: "var(--muted)" }}>
            💡 提示：伏笔在 Director v3.0 推进时会作为叙事引力自动对齐，若出现超期请在推演中规划回收。
          </div>
          <button className="primary" onClick={onClose} style={{ padding: "6px 20px" }}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
};
