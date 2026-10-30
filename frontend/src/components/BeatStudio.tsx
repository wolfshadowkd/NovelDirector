import React, { useEffect, useState } from "react";
import { api } from "../api";
import type { BeatTake, PlanBeat, PlanScene } from "../types";
import { Badge, Empty, Spinner } from "./ui";

interface BeatStudioProps {
  projectId: string;
  chapterId: string;
  chapterNo: number;
  /** Chapter is immutable (finalized / published / invalidated): no new takes. */
  locked: boolean;
  onUpdated: () => void;
}

const STYLE_OPTIONS = [
  { value: "standard", label: "标准平衡", desc: "兼顾环境描写与人物互动" },
  { value: "more_dramatic", label: "🎭 极度紧绷", desc: "强化心理张力、压迫感与氛围" },
  { value: "more_action", label: "💥 凌厉打斗", desc: "短句发力，拳拳到肉，极致冲击" },
  { value: "more_dialogue", label: "💬 台词交锋", desc: "对白针锋相对，言辞试探暗流涌动" },
  { value: "faster_pace", label: "⚡ 极速推进", desc: "删繁就简，突出即时反转与结果" },
];

export const BeatStudio: React.FC<BeatStudioProps> = ({
  projectId,
  chapterId,
  chapterNo,
  locked,
  onUpdated,
}) => {
  const [loading, setLoading] = useState(true);
  const [scenes, setScenes] = useState<PlanScene[]>([]);
  const [beats, setBeats] = useState<PlanBeat[]>([]);
  const [selectedBeatId, setSelectedBeatId] = useState<string | null>(null);

  const [takes, setTakes] = useState<BeatTake[]>([]);
  const [loadingTakes, setLoadingTakes] = useState(false);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  // Rerender form
  const [stylePreference, setStylePreference] = useState<string>("more_dramatic");
  const [customInstruction, setCustomInstruction] = useState<string>("");
  const [rerendering, setRerendering] = useState(false);
  const [adopting, setAdopting] = useState(false);
  const [creatingTransition, setCreatingTransition] = useState(false);
  const [transitionFunction, setTransitionFunction] = useState("环境烘托与心理独白");
  const [addingTransition, setAddingTransition] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Load scenes and beats
  const loadPlanData = async () => {
    setLoading(true);
    setError(null);
    try {
      const planRes = (await api.getPlan(projectId)) as any;
      const chapterScenes: PlanScene[] = (planRes.scenes || []).filter(
        (s: PlanScene) => s.chapter_id === chapterId
      );
      const chapterBeats: PlanBeat[] = (planRes.beats || []).filter(
        (b: PlanBeat) => b.chapter_id === chapterId
      );
      setScenes(chapterScenes);
      setBeats(chapterBeats);
      if (chapterBeats.length > 0 && !selectedBeatId) {
        setSelectedBeatId(chapterBeats[0].id);
      }
    } catch (err: any) {
      setError(err?.message || "无法加载拍子数据");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadPlanData();
  }, [projectId, chapterId]);

  // Load takes when selected beat changes
  const loadTakes = async (beatId: string) => {
    setLoadingTakes(true);
    setError(null);
    try {
      const rows = await api.getBeatTakes(projectId, chapterId, beatId);
      setTakes(rows);
      const active = rows.find((t) => t.is_current) || rows[0];
      setSelectedRunId(active ? active.run_id : null);
    } catch (err: any) {
      setError(err?.message || "无法加载该拍子的 Take 列表");
    } finally {
      setLoadingTakes(false);
    }
  };

  useEffect(() => {
    if (selectedBeatId) {
      loadTakes(selectedBeatId);
    }
  }, [selectedBeatId]);

  const handleRerender = async () => {
    if (!selectedBeatId) return;
    setRerendering(true);
    setError(null);
    setNotice(null);
    try {
      const newTake = await api.rerenderBeat(projectId, chapterId, selectedBeatId, {
        style_preference: stylePreference,
        custom_instruction: customInstruction.trim() || undefined,
      });
      setNotice("已生成全新 Take 并自动采纳！正文已重构。");
      await loadTakes(selectedBeatId);
      setSelectedRunId(newTake.run_id);
      onUpdated();
    } catch (err: any) {
      setError(err?.message || "拍子重生成失败");
    } finally {
      setRerendering(false);
    }
  };

  const handleAdopt = async (runId: string) => {
    if (!selectedBeatId) return;
    setAdopting(true);
    setError(null);
    setNotice(null);
    try {
      await api.adoptBeatTake(projectId, chapterId, selectedBeatId, runId);
      setNotice("已切换并采纳指定 Take！章节正文已同步更新。");
      await loadTakes(selectedBeatId);
      setSelectedRunId(runId);
      onUpdated();
    } catch (err: any) {
      setError(err?.message || "采纳版本失败");
    } finally {
      setAdopting(false);
    }
  };

  const handleCreateTransition = async () => {
    if (!selectedBeatId) return;
    setAddingTransition(true);
    setError(null);
    setNotice(null);
    try {
      const beat = beats.find((b) => b.id === selectedBeatId);
      const res = await api.createTransitionBeat(projectId, chapterId, {
        scene_id: beat?.scene_id,
        summary: transitionFunction.trim() || "心理独白与环境烘托",
      });
      setNotice(`已在选定拍子后插入过渡拍子 (Transition Beat)！无需绑定事实`);
      setCreatingTransition(false);
      await loadPlanData();
      setSelectedBeatId(res.id);
      onUpdated();
    } catch (err: any) {
      setError(err?.message || "插入过渡拍子失败");
    } finally {
      setAddingTransition(false);
    }
  };

  const selectedBeat = beats.find((b) => b.id === selectedBeatId);
  const selectedScene = selectedBeat
    ? scenes.find((s) => s.id === selectedBeat.scene_id)
    : null;
  const currentViewingTake = takes.find((t) => t.run_id === selectedRunId) || null;

  if (loading) {
    return (
      <div style={{ padding: "30px", textAlign: "center" }}>
        <Spinner label="正在读取本章拍子蓝图与镜头分配…" />
      </div>
    );
  }

  if (beats.length === 0) {
    return (
      <Empty>
        本章暂未建立细化拍子（Beat）。请先在导演台确认大纲或通过 AI 建书向导生成。
      </Empty>
    );
  }

  return (
    <div style={{ display: "grid", gridTemplateColumns: "300px 1fr", gap: "20px" }}>
      {/* Left Beat List */}
      <div
        style={{
          backgroundColor: "#161b22",
          border: "1px solid #30363d",
          borderRadius: "8px",
          padding: "14px",
          maxHeight: "700px",
          overflowY: "auto",
        }}
      >
        <div
          style={{
            fontWeight: 600,
            fontSize: "14px",
            color: "#f0f6fc",
            marginBottom: "12px",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span>第 {chapterNo} 章 镜头与拍子</span>
          <Badge tone="accent">{beats.length} 个拍子</Badge>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {beats.map((b) => {
            const sc = scenes.find((s) => s.id === b.scene_id);
            const isSelected = b.id === selectedBeatId;
            return (
              <div
                key={b.id}
                onClick={() => setSelectedBeatId(b.id)}
                style={{
                  padding: "10px 12px",
                  borderRadius: "6px",
                  backgroundColor: isSelected ? "#1f6feb22" : "#0d1117",
                  border: "1px solid",
                  borderColor: isSelected ? "#58a6ff" : "#21262d",
                  cursor: "pointer",
                  transition: "all 0.15s ease",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    marginBottom: "4px",
                  }}
                >
                  <span
                    style={{
                      fontWeight: 600,
                      fontSize: "12px",
                      color: isSelected ? "#58a6ff" : "#c9d1d9",
                    }}
                  >
                    Beat #{b.seq} · {b.beat_type}
                  </span>
                  <span style={{ fontSize: "11px", color: "#8b949e" }}>
                    {sc ? sc.location_name || `场景 ${sc.seq}` : ""}
                  </span>
                </div>
                <div
                  style={{
                    fontSize: "11px",
                    color: "#8b949e",
                    lineHeight: 1.4,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {b.delta_summary || "主线推进"}
                </div>
              </div>
            );
          })}
        </div>

        {!locked && (
          <div style={{ marginTop: "12px", borderTop: "1px dashed #30363d", paddingTop: "12px" }}>
            {!creatingTransition ? (
              <button
                className="ghost"
                style={{ width: "100%", fontSize: "12px" }}
                onClick={() => setCreatingTransition(true)}
              >
                + 插入过渡/氛围拍子
              </button>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                <span style={{ fontSize: "11px", color: "#8b949e" }}>
                  在选中的拍子后插入纯过渡拍（无事实绑定/不推状态）：
                </span>
                <input
                  type="text"
                  value={transitionFunction}
                  onChange={(e) => setTransitionFunction(e.target.value)}
                  placeholder="叙事功能（如：心理独白、环境过渡）"
                  style={{
                    padding: "6px 8px",
                    fontSize: "12px",
                    backgroundColor: "#0d1117",
                    border: "1px solid #30363d",
                    borderRadius: "4px",
                    color: "#c9d1d9",
                  }}
                />
                <div style={{ display: "flex", gap: "6px", justifyContent: "flex-end" }}>
                  <button
                    className="ghost"
                    style={{ fontSize: "11px", padding: "4px 8px" }}
                    onClick={() => setCreatingTransition(false)}
                    disabled={addingTransition}
                  >
                    取消
                  </button>
                  <button
                    className="primary"
                    style={{ fontSize: "11px", padding: "4px 8px" }}
                    onClick={handleCreateTransition}
                    disabled={addingTransition}
                  >
                    {addingTransition ? "插入中…" : "确认插入"}
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Right Studio Area */}
      <div
        style={{
          backgroundColor: "#161b22",
          border: "1px solid #30363d",
          borderRadius: "8px",
          padding: "18px",
          display: "flex",
          flexDirection: "column",
          gap: "16px",
        }}
      >
        {selectedBeat && (
          <div>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "flex-start",
                borderBottom: "1px solid #21262d",
                paddingBottom: "12px",
                marginBottom: "12px",
              }}
            >
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                  <h3 style={{ margin: 0, fontSize: "16px", color: "#f0f6fc" }}>
                    Beat #{selectedBeat.seq} 细化工作台
                  </h3>
                  <Badge tone="good">{selectedBeat.beat_type}</Badge>
                </div>
                {selectedScene && (
                  <div style={{ fontSize: "12px", color: "#8b949e", marginTop: "4px" }}>
                    📍 场景地点：{selectedScene.location_name || "未指定"} ｜ 冲突：
                    {selectedScene.conflict || "待发生"}
                  </div>
                )}
                <div style={{ fontSize: "12px", color: "#c9d1d9", marginTop: "4px" }}>
                  🎯 拍子意图：{selectedBeat.delta_summary || "暂无描述"}
                </div>
              </div>
            </div>

            {error && (
              <div
                style={{
                  backgroundColor: "#da363322",
                  border: "1px solid #f85149",
                  color: "#ff7b72",
                  padding: "8px 12px",
                  borderRadius: "6px",
                  fontSize: "12px",
                  marginBottom: "10px",
                }}
              >
                {error}
              </div>
            )}
            {notice && (
              <div
                style={{
                  backgroundColor: "#23863622",
                  border: "1px solid #2ea043",
                  color: "#7ee787",
                  padding: "8px 12px",
                  borderRadius: "6px",
                  fontSize: "12px",
                  marginBottom: "10px",
                }}
              >
                {notice}
              </div>
            )}

            {/* Reroll Configuration Bar */}
            <div
              style={{
                backgroundColor: "#0d1117",
                border: "1px solid #30363d",
                borderRadius: "8px",
                padding: "14px",
                marginBottom: "16px",
              }}
            >
              <div style={{ fontWeight: 600, fontSize: "13px", color: "#f0f6fc", marginBottom: "8px" }}>
                🎲 换个写法 (Re-roll / 生成新 Take)
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginBottom: "10px" }}>
                {STYLE_OPTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    onClick={() => setStylePreference(opt.value)}
                    style={{
                      padding: "6px 12px",
                      borderRadius: "6px",
                      backgroundColor: stylePreference === opt.value ? "#1f6feb" : "#21262d",
                      border: "1px solid",
                      borderColor: stylePreference === opt.value ? "#58a6ff" : "#30363d",
                      color: stylePreference === opt.value ? "#ffffff" : "#c9d1d9",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: stylePreference === opt.value ? 600 : 400,
                    }}
                    title={opt.desc}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              <div style={{ display: "flex", gap: "10px" }}>
                <input
                  type="text"
                  value={customInstruction}
                  onChange={(e) => setCustomInstruction(e.target.value)}
                  placeholder="可选自定义微调指令（如：加一句主角内心独白、强化周围路人震惊反应...）"
                  style={{
                    flex: 1,
                    backgroundColor: "#161b22",
                    border: "1px solid #30363d",
                    borderRadius: "6px",
                    padding: "8px 12px",
                    color: "#f0f6fc",
                    fontSize: "12px",
                  }}
                  disabled={rerendering || locked}
                />
                <button
                  className="primary"
                  onClick={handleRerender}
                  disabled={rerendering || locked}
                  style={{ whiteSpace: "nowrap", padding: "8px 16px", fontSize: "12px" }}
                >
                  {rerendering ? <Spinner label="渲染中…" /> : "🎲 生成此写法"}
                </button>
              </div>
            </div>

            {/* Takes Gallery */}
            <div>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: "10px",
                }}
              >
                <div style={{ fontWeight: 600, fontSize: "13px", color: "#f0f6fc" }}>
                  🎬 历史 Take 镜头库 ({takes.length} 个版本)
                </div>
                {currentViewingTake && !currentViewingTake.is_current && (
                  <button
                    className="primary"
                    onClick={() => handleAdopt(currentViewingTake.run_id)}
                    disabled={adopting || locked}
                    style={{ fontSize: "12px", padding: "4px 12px" }}
                  >
                    {adopting ? "采纳中…" : "✓ 采纳当前查看的 Take"}
                  </button>
                )}
              </div>

              {loadingTakes ? (
                <div style={{ padding: "20px", textAlign: "center" }}>
                  <Spinner label="读取 Takes…" />
                </div>
              ) : takes.length === 0 ? (
                <Empty>
                  暂无独立 Take 记录。点击上方「🎲 换个写法」可立即为该 Beat 生成多版本备选。
                </Empty>
              ) : (
                <div>
                  {/* Take Tabs */}
                  <div style={{ display: "flex", gap: "8px", marginBottom: "12px", overflowX: "auto" }}>
                    {takes.map((t, idx) => {
                      const isSelected = t.run_id === selectedRunId;
                      return (
                        <button
                          key={t.run_id}
                          onClick={() => setSelectedRunId(t.run_id)}
                          style={{
                            padding: "6px 12px",
                            borderRadius: "6px",
                            backgroundColor: isSelected ? "#21262d" : "#0d1117",
                            border: "1px solid",
                            borderColor: isSelected ? "#58a6ff" : "#30363d",
                            color: isSelected ? "#58a6ff" : "#8b949e",
                            cursor: "pointer",
                            fontSize: "12px",
                            fontWeight: isSelected ? 600 : 400,
                            display: "flex",
                            alignItems: "center",
                            gap: "6px",
                            whiteSpace: "nowrap",
                          }}
                        >
                          <span>Take #{takes.length - idx}</span>
                          {t.is_current && <Badge tone="good">已采纳</Badge>}
                        </button>
                      );
                    })}
                  </div>

                  {/* Active Take Content Card */}
                  {currentViewingTake && (
                    <div
                      style={{
                        backgroundColor: "#0d1117",
                        border: "1px solid",
                        borderColor: currentViewingTake.is_current ? "#238636" : "#30363d",
                        borderRadius: "8px",
                        padding: "16px",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          fontSize: "11px",
                          color: "#8b949e",
                          marginBottom: "12px",
                          borderBottom: "1px solid #21262d",
                          paddingBottom: "8px",
                        }}
                      >
                        <div>
                          <span>模型：{currentViewingTake.model || "默认模型"}</span>
                          <span style={{ margin: "0 8px" }}>·</span>
                          <span>生成时间：{new Date(currentViewingTake.created_at).toLocaleString()}</span>
                        </div>
                        {currentViewingTake.is_current ? (
                          <span style={{ color: "#7ee787", fontWeight: 600 }}>
                            ● 当前正在使用的正文片段
                          </span>
                        ) : (
                          <span style={{ color: "#d29922" }}>○ 备选历史版本（未采纳）</span>
                        )}
                      </div>

                      <div
                        style={{
                          fontSize: "14px",
                          lineHeight: 1.8,
                          color: "#e6edf3",
                          fontFamily: "var(--font-serif, serif)",
                          whiteSpace: "pre-wrap",
                        }}
                      >
                        {currentViewingTake.content}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
