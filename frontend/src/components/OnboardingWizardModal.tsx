import React, { useEffect, useState } from "react";
import { api } from "../api";
import type {
  BenchmarkWork,
  OnboardingAnalyzeResult,
  OnboardingBibleResult,
  OnboardingMarketFitResult,
  OnboardingPlanResult,
} from "../types";
import { Badge } from "./ui";


interface OnboardingWizardModalProps {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (projectId: string, firstChapterId: string) => void;
  /** Resume an interrupted wizard from this `planning` project (§15.3). */
  resumeProjectId?: string | null;
}

type LengthPreset = "compact" | "standard" | "rich";

const LENGTH_PRESETS: { value: LengthPreset; label: string; hint: string }[] = [
  { value: "compact", label: "精简", hint: "平台区间下限，节奏快、信息密度高" },
  { value: "standard", label: "标准", hint: "平台区间中位，商业连载常见篇幅" },
  { value: "rich", label: "丰满", hint: "平台区间上限，留足氛围与心理描写" },
];

/** 标杆匹配程度的中文标签：让作者知道这条建议该借多少。 */
const BENCHMARK_MATCH_LABEL: Record<string, string> = {
  author: "作者指定",
  exact: "同平台·同题材",
  genre_cross_platform: "同题材·跨平台",
  platform_other_genre: "同平台·近题材",
  any: "通用参考",
};

const INSPIRATION_TEMPLATES = [
  {
    tag: "赛博修真",
    title: "赛博机修工：我能解析神级词条",
    idea: "主角穿越到宗门与巨型财阀共治的赛博修仙世界，表面是底层报废法宝维修杂工，觉醒万物解析之眼，能提取重铸神品词条，在暗流涌动的各方势力中步步破局逆袭。",
    genre: "scifi",
    platform: "fanqie",
  },
  {
    tag: "末日囤货",
    title: "全球冰封：我打造了末日安全屋",
    idea: "极端天灾极寒冰河降临前三十天，主角带着记忆重生，觉醒无限空间异能，掏空资产百亿囤货，打造超合金地底避难所，复仇前世背叛者，极致利己爽感。",
    genre: "apocalypse",
    platform: "fanqie",
  },
  {
    tag: "悬疑调查",
    title: "旧日之钟：第十三声钟响",
    idea: "雾港每隔一段时间便会在深夜重置时间，被重置的人会渐渐被抹去存在。主角发现死去的妹妹留下的停摆怀表，顺着神秘学仪式与调查员线索，打破无限循环的生死宿命。",
    genre: "suspense",
    platform: "qidian",
  },
  {
    tag: "凡人苟道",
    title: "长生仙途：从培育灵草开始",
    idea: "资质平平的凡人少年偶得神秘绿玉灵液，可催熟万年灵草。身处尔虞我诈的残酷修真宗门，主角谨小慎微、杀伐果断、步步为营，以大毅力稳扎稳打飞升仙界。",
    genre: "xianxia",
    platform: "qidian",
  },
];

export const OnboardingWizardModal: React.FC<OnboardingWizardModalProps> = ({
  isOpen,
  onClose,
  onCreated,
  resumeProjectId,
}) => {
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);
  /** `planning` project that stores this wizard's progress; created on step 1→2. */
  const [draftProjectId, setDraftProjectId] = useState<string | null>(null);

  // Step 1 Form
  const [ideaText, setIdeaText] = useState(INSPIRATION_TEMPLATES[0].idea);
  const [platformId, setPlatformId] = useState<string>("fanqie");
  const [genrePrimary, setGenrePrimary] = useState<string>("scifi");

  // Step Data
  const [benchmarks, setBenchmarks] = useState<BenchmarkWork[]>([]);
  const [selectedBenchmarkId, setSelectedBenchmarkId] = useState<string>("");

  const [analyzing, setAnalyzing] = useState(false);
  const [analysisResult, setAnalysisResult] = useState<OnboardingAnalyzeResult | null>(null);
  const [selectedTitle, setSelectedTitle] = useState<string>("");

  const [evaluatingFit, setEvaluatingFit] = useState(false);
  const [fitBusy, setFitBusy] = useState(false);
  const [marketFitResult, setMarketFitResult] = useState<OnboardingMarketFitResult | null>(null);

  const [generatingBible, setGeneratingBible] = useState(false);
  const [bibleResult, setBibleResult] = useState<OnboardingBibleResult | null>(null);

  const [generatingPlan, setGeneratingPlan] = useState(false);
  const [planResult, setPlanResult] = useState<OnboardingPlanResult | null>(null);
  // FR-ONB-08：档位决定每章几拍。规划阶段就定下来，写库时逐章落
  // `chapters.length_preset`，导演台只在未定稿前允许改。
  const [lengthPreset, setLengthPreset] = useState<LengthPreset>("standard");

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isOpen) {
      api.getBenchmarks().then((b) => {
        setBenchmarks(b);
        if (b.length > 0) setSelectedBenchmarkId(b[0].id);
      });
    }
  }, [isOpen]);

  // Restore an interrupted wizard: the shelf sends us back with the draft id,
  // and every generated artefact comes from `projects.setup_state`.
  useEffect(() => {
    if (!isOpen) return;
    if (!resumeProjectId) {
      setDraftProjectId(null);
      setStep(1);
      setAnalysisResult(null);
      setMarketFitResult(null);
      setBibleResult(null);
      setPlanResult(null);
      return;
    }
    let cancelled = false;
    api
      .getProject(resumeProjectId)
      .then(({ project }) => {
        if (cancelled) return;
        const setup = (project.setup_state ?? {}) as {
          step?: number;
          drafts?: Record<string, unknown>;
        };
        const drafts = (setup.drafts ?? {}) as Record<string, unknown>;
        setDraftProjectId(resumeProjectId);
        if (typeof drafts.idea === "string") setIdeaText(drafts.idea);
        if (typeof drafts.platform_id === "string") setPlatformId(drafts.platform_id);
        if (typeof drafts.genre_primary === "string") setGenrePrimary(drafts.genre_primary);
        if (
          drafts.length_preset === "compact" ||
          drafts.length_preset === "standard" ||
          drafts.length_preset === "rich"
        ) {
          setLengthPreset(drafts.length_preset);
        }
        if (typeof drafts.title === "string") setSelectedTitle(drafts.title);
        if (drafts.analysis) setAnalysisResult(drafts.analysis as OnboardingAnalyzeResult);
        if (drafts.market_fit) setMarketFitResult(drafts.market_fit as OnboardingMarketFitResult);
        if (drafts.bible) setBibleResult(drafts.bible as OnboardingBibleResult);
        if (drafts.plan) setPlanResult(drafts.plan as OnboardingPlanResult);

        // Never land on a step whose inputs are missing (a draft saved before
        // generation finished must fall back to the step that can run).
        let target = Math.min(4, Math.max(1, Number(setup.step) || 1));
        if (target >= 4 && !drafts.plan) target = 3;
        if (target >= 3 && !drafts.bible) target = 2;
        if (target >= 2 && !drafts.analysis) target = 1;
        setStep(target as 1 | 2 | 3 | 4);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [isOpen, resumeProjectId]);

  /**
   * Persists the wizard so closing the tab is not data loss. Failing to save
   * must never block the flow, so errors are swallowed on purpose.
   */
  const persistProgress = async (
    nextStep: number,
    patch: Record<string, unknown> = {},
  ) => {
    const drafts: Record<string, unknown> = {
      idea: ideaText,
      platform_id: platformId,
      genre_primary: genrePrimary,
      title: selectedTitle,
      analysis: analysisResult,
      market_fit: marketFitResult,
      bible: bibleResult,
      plan: planResult,
      length_preset: lengthPreset,
      ...patch,
    };
    try {
      if (draftProjectId) {
        await api.saveSetupState(draftProjectId, { step: nextStep, drafts });
        return;
      }
      const created = await api.createOnboardingDraft({
        seed_idea: ideaText,
        title: selectedTitle || undefined,
        genre_primary: genrePrimary,
        platform_id: platformId,
        step: nextStep,
        drafts,
      });
      setDraftProjectId(created.id);
    } catch {
      /* progress is best-effort */
    }
  };

  if (!isOpen) return null;

  // Step 1 -> 2: Run Analysis & Fit
  const handleRunAnalysis = async () => {
    setAnalyzing(true);
    setError(null);
    try {
      const res = await api.analyzeIdea({
        idea: ideaText,
        genre_primary: genrePrimary,
        platform_id: platformId,
      });
      setAnalysisResult(res);
      setSelectedTitle(res.titles[0] || "我的小说");
      setGenrePrimary(res.suggested_genre || genrePrimary);
      setPlatformId(res.suggested_platform || platformId);

      // Auto trigger market fit
      setEvaluatingFit(true);
      const fit = await api.evaluateMarketFit({
        idea_summary: ideaText,
        genre_primary: res.suggested_genre || genrePrimary,
        platform_id: res.suggested_platform || platformId,
        benchmark_work_id: selectedBenchmarkId || undefined,
      });
      setMarketFitResult(fit);
      setStep(2);
      await persistProgress(2, { analysis: res, market_fit: fit, title: res.titles[0] });
    } catch (err: any) {
      setError(err?.message || "创意解析失败，请检查模型连接或重试");
    } finally {
      setAnalyzing(false);
      setEvaluatingFit(false);
    }
  };

  // Step 2：重算商业对标。模型偶尔会照抄骨架/给不出可用结果，
  // 以前只能退回第 1 步重来（还会连带重跑创意解析），这里给一个就地重试入口。
  const handleRegenerateFit = async (benchmarkId?: string) => {
    setFitBusy(true);
    setError(null);
    try {
      const fit = await api.evaluateMarketFit({
        idea_summary: ideaText,
        genre_primary: genrePrimary,
        platform_id: platformId,
        benchmark_work_id: benchmarkId || undefined,
      });
      setMarketFitResult(fit);
      await persistProgress(step, { market_fit: fit });
    } catch (err: any) {
      setError(err?.message || "商业对标重算失败，请稍后重试");
    } finally {
      setFitBusy(false);
    }
  };

  // Step 2 -> 3: Generate World Bible
  const handleGenerateBible = async () => {
    if (!analysisResult) return;
    setGeneratingBible(true);
    setError(null);
    try {
      const res = await api.generateWorldBible({
        title: selectedTitle,
        seed_idea: ideaText,
        genre_primary: genrePrimary,
        platform_id: platformId,
        golden_finger: analysisResult.golden_finger,
        protagonist_name: analysisResult.protagonist?.name,
      });
      setBibleResult(res);
      setStep(3);
      await persistProgress(3, { bible: res });
    } catch (err: any) {
      setError(err?.message || "世界观设定生成失败");
    } finally {
      setGeneratingBible(false);
    }
  };

  // Step 3 -> 4: Generate Cascade Plan
  const handleGeneratePlan = async () => {
    if (!bibleResult) return;
    setGeneratingPlan(true);
    setError(null);
    try {
      const res = await api.generateStoryPlan({
        title: selectedTitle,
        genre_primary: genrePrimary,
        platform_id: platformId,
        world_bible: bibleResult,
        characters: bibleResult.characters,
        length_preset: lengthPreset,
        // 草稿项目里可能已经有作者意图，规划阶段就要服从它（FR-DIR-13）。
        project_id: draftProjectId,
      });
      setPlanResult(res);
      setStep(4);
      await persistProgress(4, { plan: res, length_preset: lengthPreset });
    } catch (err: any) {
      setError(err?.message || "大纲与前三章规划生成失败");
    } finally {
      setGeneratingPlan(false);
    }
  };

  // Step 4: Finalize & Instantiate Project
  const handleComplete = async () => {
    if (!analysisResult || !bibleResult || !planResult) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.completeOnboarding({
        title: selectedTitle,
        seed_idea: ideaText,
        genre_primary: genrePrimary,
        platform_id: platformId,
        tone: analysisResult.tone,
        world_bible: bibleResult,
        characters: bibleResult.characters,
        factions: bibleResult.factions,
        plan: planResult,
        // Reuse the draft row so the shelf never keeps an orphan 「立项中」 book.
        project_id: draftProjectId,
        selling_points: analysisResult.selling_points,
        length_preset: lengthPreset,
      });
      setDraftProjectId(null);
      onCreated(res.project_id, res.first_chapter_id);
      onClose();
    } catch (err: any) {
      setError(err?.message || "建书实例化入库失败");
    } finally {
      setSubmitting(false);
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
          width: "920px",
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
            <span style={{ fontSize: "20px" }}>✨</span>
            <h2 style={{ margin: 0, fontSize: "17px", color: "#f0f6fc", fontWeight: 600 }}>
              AI 商业网文建书向导 (Onboarding Pipeline)
            </h2>
            <Badge tone="accent">PRD M2 全流程</Badge>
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

        {/* Steps Breadcrumb */}
        <div
          style={{
            display: "flex",
            borderBottom: "1px solid #30363d",
            backgroundColor: "#0d1117",
            padding: "10px 20px",
            gap: "10px",
          }}
        >
          {[
            { num: 1, title: "1. 核心创意解析" },
            { num: 2, title: "2. 商业对标与节奏" },
            { num: 3, title: "3. 世界观与角色集" },
            { num: 4, title: "4. 黄金三章规划" },
          ].map((s) => (
            <div
              key={s.num}
              style={{
                flex: 1,
                padding: "8px 12px",
                borderRadius: "6px",
                backgroundColor: step === s.num ? "#1f6feb22" : "transparent",
                border: step === s.num ? "1px solid #1f6feb" : "1px solid transparent",
                color: step === s.num ? "#58a6ff" : step > s.num ? "#7ee787" : "#6e7681",
                fontSize: "12px",
                fontWeight: step === s.num ? 600 : 400,
                display: "flex",
                alignItems: "center",
                gap: "6px",
              }}
            >
              <span>{step > s.num ? "✓" : s.num}</span>
              <span>{s.title}</span>
            </div>
          ))}
        </div>

        {/* Body Content */}
        <div style={{ padding: "20px", overflowY: "auto", flex: 1, fontSize: "13px" }}>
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

          {/* STEP 1: Idea Input */}
          {step === 1 && (
            <div>
              <div style={{ marginBottom: "14px" }}>
                <label style={{ display: "block", marginBottom: "8px", fontWeight: 600, color: "#f0f6fc" }}>
                  💡 快速灵感模板（点击一键应用）：
                </label>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" }}>
                  {INSPIRATION_TEMPLATES.map((tmpl) => (
                    <div
                      key={tmpl.tag}
                      onClick={() => {
                        setIdeaText(tmpl.idea);
                        setGenrePrimary(tmpl.genre);
                        setPlatformId(tmpl.platform);
                      }}
                      style={{
                        padding: "10px 14px",
                        backgroundColor: "#21262d",
                        border: "1px solid #30363d",
                        borderRadius: "8px",
                        cursor: "pointer",
                        transition: "all 0.15s ease",
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.borderColor = "#58a6ff")}
                      onMouseLeave={(e) => (e.currentTarget.style.borderColor = "#30363d")}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "4px" }}>
                        <span style={{ fontWeight: 600, color: "#58a6ff" }}>{tmpl.tag}</span>
                        <span style={{ fontSize: "11px", color: "#8b949e" }}>
                          {tmpl.platform === "fanqie" ? "番茄" : "起点"}
                        </span>
                      </div>
                      <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "4px", fontWeight: 500 }}>
                        {tmpl.title}
                      </div>
                      <div style={{ fontSize: "11px", color: "#8b949e", lineHeight: 1.4 }}>
                        {tmpl.idea.slice(0, 50)}...
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div style={{ marginBottom: "14px" }}>
                <label style={{ display: "block", marginBottom: "6px", fontWeight: 600, color: "#f0f6fc" }}>
                  📝 故事创意 / 核心脑洞：
                </label>
                <textarea
                  value={ideaText}
                  onChange={(e) => setIdeaText(e.target.value)}
                  rows={4}
                  style={{
                    width: "100%",
                    boxSizing: "border-box",
                    backgroundColor: "#0d1117",
                    border: "1px solid #30363d",
                    borderRadius: "6px",
                    padding: "10px",
                    color: "#f0f6fc",
                    fontSize: "13px",
                    lineHeight: 1.5,
                  }}
                  placeholder="描述您的核心主角、生存困境、金手指/系统机制或主要爽点..."
                />
              </div>

              <div style={{ display: "flex", gap: "16px", marginBottom: "16px" }}>
                <div style={{ flex: 1 }}>
                  <label style={{ display: "block", marginBottom: "6px", color: "#8b949e" }}>
                    首发投放平台：
                  </label>
                  <select
                    value={platformId}
                    onChange={(e) => setPlatformId(e.target.value)}
                    style={{
                      width: "100%",
                      backgroundColor: "#0d1117",
                      border: "1px solid #30363d",
                      borderRadius: "6px",
                      padding: "8px 10px",
                      color: "#f0f6fc",
                    }}
                  >
                    <option value="fanqie">番茄小说（快节奏、前三章极速打脸爽感、高情绪反馈）</option>
                    <option value="qidian">起点中文网（深设定、慢热铺陈、世界观沉浸感）</option>
                  </select>
                </div>
                <div style={{ flex: 1 }}>
                  <label style={{ display: "block", marginBottom: "6px", color: "#8b949e" }}>
                    核心题材流派：
                  </label>
                  <select
                    value={genrePrimary}
                    onChange={(e) => setGenrePrimary(e.target.value)}
                    style={{
                      width: "100%",
                      backgroundColor: "#0d1117",
                      border: "1px solid #30363d",
                      borderRadius: "6px",
                      padding: "8px 10px",
                      color: "#f0f6fc",
                    }}
                  >
                    <option value="scifi">科幻 / 赛博朋克</option>
                    <option value="apocalypse">末世危机 / 安全屋囤货</option>
                    <option value="xianxia">传统仙侠 / 凡人流</option>
                    <option value="suspense">悬疑克苏鲁 / 调查员</option>
                    <option value="time_loop">时间循环 / 智斗生死游戏</option>
                    <option value="light_comedy">轻喜剧 / 反套路爽文</option>
                  </select>
                </div>
              </div>

              <div style={{ marginBottom: "16px" }}>
                <label style={{ display: "block", marginBottom: "6px", color: "#8b949e" }}>
                  对标基准作品（可选）：
                </label>
                <select
                  value={selectedBenchmarkId}
                  onChange={(e) => setSelectedBenchmarkId(e.target.value)}
                  style={{
                    width: "100%",
                    backgroundColor: "#0d1117",
                    border: "1px solid #30363d",
                    borderRadius: "6px",
                    padding: "8px 10px",
                    color: "#f0f6fc",
                  }}
                >
                  <option value="">自动根据题材匹配基准库</option>
                  {benchmarks.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.title} - {b.platform_id === "fanqie" ? "番茄" : "起点"} ({b.genre_primary})
                    </option>
                  ))}
                </select>
              </div>
            </div>
          )}

          {/* STEP 2: Market Fit & Benchmarks */}
          {step === 2 && analysisResult && marketFitResult && (
            <div>
              <div style={{ marginBottom: "16px" }}>
                <label style={{ display: "block", marginBottom: "6px", fontWeight: 600, color: "#f0f6fc" }}>
                  📚 备选爆款书名推荐（点击选中）：
                </label>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
                  {analysisResult.titles.map((t) => (
                    <button
                      key={t}
                      onClick={() => setSelectedTitle(t)}
                      style={{
                        padding: "8px 14px",
                        borderRadius: "20px",
                        backgroundColor: selectedTitle === t ? "#1f6feb" : "#21262d",
                        border: "1px solid",
                        borderColor: selectedTitle === t ? "#58a6ff" : "#30363d",
                        color: selectedTitle === t ? "#ffffff" : "#c9d1d9",
                        cursor: "pointer",
                        fontWeight: selectedTitle === t ? 600 : 400,
                        fontSize: "13px",
                      }}
                    >
                      {selectedTitle === t ? "✓ " : ""}
                      {t}
                    </button>
                  ))}
                </div>
              </div>

              {/* Analysis Cards */}
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "12px", marginBottom: "16px" }}>
                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d" }}>
                  <div style={{ color: "#e3b341", fontWeight: 600, marginBottom: "6px" }}>
                    ⚡ 金手指/外挂设计
                  </div>
                  <div style={{ fontSize: "13px", color: "#f0f6fc", fontWeight: 600, marginBottom: "4px" }}>
                    {analysisResult.golden_finger.name}
                  </div>
                  <div style={{ color: "#8b949e", fontSize: "12px", marginBottom: "4px" }}>
                    <strong>机制：</strong>{analysisResult.golden_finger.mechanism}
                  </div>
                  <div style={{ color: "#8b949e", fontSize: "12px" }}>
                    <strong>代价限制：</strong>{analysisResult.golden_finger.cost}
                  </div>
                </div>

                <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "8px", border: "1px solid #30363d" }}>
                  <div style={{ color: "#58a6ff", fontWeight: 600, marginBottom: "6px" }}>
                    👤 主角人设档案
                  </div>
                  <div style={{ fontSize: "13px", color: "#f0f6fc", fontWeight: 600, marginBottom: "4px" }}>
                    {analysisResult.protagonist.name}（{analysisResult.protagonist.identity}）
                  </div>
                  <div style={{ color: "#8b949e", fontSize: "12px", marginBottom: "4px" }}>
                    <strong>核心渴望：</strong>{analysisResult.protagonist.core_desire}
                  </div>
                  <div style={{ color: "#8b949e", fontSize: "12px" }}>
                    <strong>核心恐惧：</strong>{analysisResult.protagonist.core_fear}
                  </div>
                </div>
              </div>

              {/* Market Fit Advice */}
              <div style={{ backgroundColor: "#1c2128", border: "1px solid #30363d", borderRadius: "8px", padding: "14px", marginBottom: "16px" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", marginBottom: "10px", flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                    <span style={{ fontSize: "16px" }}>🎯</span>
                    <strong style={{ color: "#f0f6fc" }}>
                      对标作品：《{marketFitResult.benchmark_title}》
                    </strong>
                    {marketFitResult.benchmark_match && (
                      <Badge tone="neutral">{BENCHMARK_MATCH_LABEL[marketFitResult.benchmark_match]}</Badge>
                    )}
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                    {marketFitResult.innovation_score == null ? (
                      <Badge tone="neutral">创新可行度：未评估</Badge>
                    ) : (
                      <Badge tone={marketFitResult.innovation_score >= 80 ? "good" : "warn"}>
                        创新可行度：{marketFitResult.innovation_score} 分
                      </Badge>
                    )}
                    <button
                      className="ghost"
                      onClick={() => handleRegenerateFit(selectedBenchmarkId || undefined)}
                      disabled={fitBusy}
                    >
                      {fitBusy ? "重算中…" : "重新生成"}
                    </button>
                  </div>
                </div>

                {marketFitResult.degraded && (
                  <div className="check-banner check-warn" style={{ marginBottom: "10px" }}>
                    <b>⚠️ 模型未返回可用结果</b>
                    <span>
                      以下是按「{genrePrimary}」题材给的通用节奏模板，<b>不是针对这本书的判断</b>。
                      分数留空即为这个原因。可以点「重新生成」再试一次。
                    </span>
                  </div>
                )}

                <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "8px" }}>
                  <strong>前三章节奏指导：</strong>{marketFitResult.pace_advice}
                </div>
                <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "8px" }}>
                  <strong>爽点兑现周期：</strong>{marketFitResult.payoff_cycle}
                </div>
                <div>
                  <strong style={{ color: "#f85149", fontSize: "12px" }}>⚠️ 网文毒点避坑预警：</strong>
                  <ul style={{ margin: "4px 0 0 16px", padding: 0, color: "#ff7b72", fontSize: "12px" }}>
                    {marketFitResult.toxic_warnings.map((w, idx) => (
                      <li key={idx}>{w}</li>
                    ))}
                  </ul>
                </div>
                {(marketFitResult.suggestions ?? []).length > 0 && (
                  <div style={{ marginTop: "10px" }}>
                    <strong style={{ color: "#58a6ff", fontSize: "12px" }}>🔧 商业化提升建议：</strong>
                    <ol style={{ margin: "4px 0 0 16px", padding: 0, color: "#c9d1d9", fontSize: "12px" }}>
                      {(marketFitResult.suggestions ?? []).map((s, idx) => (
                        <li key={idx}>{s}</li>
                      ))}
                    </ol>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* STEP 3: World Bible & Characters */}
          {step === 3 && bibleResult && (
            <div>
              <div style={{ marginBottom: "16px" }}>
                <h4 style={{ margin: "0 0 8px 0", color: "#f0f6fc" }}>
                  ⚡ 力量体系：{bibleResult.power_system.name}
                </h4>
                <p style={{ color: "#8b949e", fontSize: "12px", margin: "0 0 10px 0" }}>
                  {bibleResult.power_system.description}
                </p>
                {(bibleResult.power_system.levels ?? []).length === 0 ? (
                  <div
                    style={{
                      backgroundColor: "#0d1117",
                      padding: "10px 12px",
                      borderRadius: "6px",
                      border: "1px solid #30363d",
                      fontSize: "12px",
                      color: "#8b949e",
                    }}
                  >
                    本题材没有等级阶梯，力量来自资源、信息与关系网。
                  </div>
                ) : (
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
                      gap: "8px",
                    }}
                  >
                    {(bibleResult.power_system.levels ?? []).map((lvl) => (
                      <div
                        key={lvl.level}
                        style={{
                          backgroundColor: "#0d1117",
                          padding: "8px 10px",
                          borderRadius: "6px",
                          border: "1px solid #30363d",
                          textAlign: "center",
                        }}
                      >
                        <div style={{ fontSize: "11px", color: "#8b949e" }}>层级 {lvl.level}</div>
                        <div style={{ fontWeight: 600, color: "#58a6ff", margin: "2px 0" }}>
                          {lvl.name}
                        </div>
                        <div style={{ fontSize: "10px", color: "#8b949e", lineHeight: 1.2 }}>
                          {lvl.feature}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div style={{ marginBottom: "16px" }}>
                <h4 style={{ margin: "0 0 8px 0", color: "#f0f6fc" }}>👥 主要登场角色</h4>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "10px" }}>
                  {bibleResult.characters.map((c) => {
                    const roleColor =
                      c.role === "protagonist"
                        ? "#58a6ff"
                        : c.role === "antagonist"
                        ? "#f85149"
                        : "#7ee787";
                    const roleLabel =
                      c.role === "protagonist" ? "主角" : c.role === "antagonist" ? "反派" : "重要配角";
                    return (
                      <div
                        key={c.name}
                        style={{
                          backgroundColor: "#0d1117",
                          padding: "10px",
                          borderRadius: "6px",
                          border: "1px solid #30363d",
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "4px" }}>
                          <strong style={{ color: "#f0f6fc" }}>{c.name}</strong>
                          <span style={{ color: roleColor, fontSize: "11px", fontWeight: 600 }}>
                            {roleLabel}
                          </span>
                        </div>
                        <div style={{ fontSize: "11px", color: "#8b949e", marginBottom: "2px" }}>
                          目标：{c.core_desire}
                        </div>
                        <div style={{ fontSize: "11px", color: "#8b949e" }}>
                          性格：{c.traits?.join("、")}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              <div style={{ backgroundColor: "#0d1117", padding: "12px", borderRadius: "6px", border: "1px solid #30363d" }}>
                <div style={{ color: "#d2a8ff", fontWeight: 600, fontSize: "12px", marginBottom: "4px" }}>
                  🔒 世界隐藏真相（供全书暗线伏笔）：
                </div>
                <div style={{ fontSize: "12px", color: "#c9d1d9" }}>
                  {bibleResult.hidden_truth}
                </div>
              </div>

              {/* FR-ONB-08：篇幅档位在规划这一步定，直接决定每章几拍。 */}
              <div style={{ marginTop: "16px" }}>
                <h4 style={{ margin: "0 0 8px 0", color: "#f0f6fc" }}>📏 篇幅档位</h4>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "10px" }}>
                  {LENGTH_PRESETS.map((preset) => {
                    const active = lengthPreset === preset.value;
                    return (
                      <button
                        key={preset.value}
                        type="button"
                        onClick={() => setLengthPreset(preset.value)}
                        style={{
                          textAlign: "left",
                          padding: "10px 12px",
                          borderRadius: "6px",
                          cursor: "pointer",
                          backgroundColor: active ? "#1f6feb22" : "#0d1117",
                          border: `1px solid ${active ? "#1f6feb" : "#30363d"}`,
                          color: active ? "#58a6ff" : "#c9d1d9",
                        }}
                      >
                        <div style={{ fontWeight: 600, fontSize: "12px", marginBottom: "2px" }}>
                          {preset.label}
                        </div>
                        <div style={{ fontSize: "11px", color: "#8b949e", lineHeight: 1.35 }}>
                          {preset.hint}
                        </div>
                      </button>
                    );
                  })}
                </div>
                <div style={{ fontSize: "11px", color: "#6e7681", marginTop: "6px" }}>
                  改档后重新生成本步细纲即可生效；建书后仍可在导演台调整，章节定稿后不再允许。
                </div>
              </div>
            </div>
          )}

          {/* STEP 4: Cascade Story Plan */}
          {step === 4 && planResult && (
            <div>
              <div
                style={{
                  backgroundColor: "#1c2128",
                  padding: "12px 16px",
                  borderRadius: "8px",
                  border: "1px solid #30363d",
                  marginBottom: "16px",
                }}
              >
                <div style={{ fontSize: "14px", fontWeight: 600, color: "#58a6ff", marginBottom: "4px" }}>
                  📖 {planResult.volume_title}
                </div>
                <div style={{ fontSize: "12px", color: "#8b949e" }}>
                  <strong>本卷核心主线矛盾：</strong>{planResult.volume_goal}
                </div>
              </div>

              <h4 style={{ margin: "0 0 10px 0", color: "#f0f6fc" }}>
                🔥 黄金前三章细纲规划（已自动编排场景与拍子）：
              </h4>
              <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
                {planResult.chapters.map((ch) => (
                  <div
                    key={ch.chapter_no}
                    style={{
                      backgroundColor: "#0d1117",
                      border: "1px solid #30363d",
                      borderRadius: "8px",
                      padding: "14px",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "6px" }}>
                      <strong style={{ color: "#f0f6fc", fontSize: "14px" }}>
                        第 {ch.chapter_no} 章：{ch.title}
                      </strong>
                      <Badge tone={ch.chapter_no === 1 ? "accent" : "neutral"}>
                        {ch.chapter_no === 1 ? "立即开篇" : "大纲就绪"}
                      </Badge>
                    </div>
                    <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "4px" }}>
                      <strong>核心目标：</strong>{ch.goal_text}
                    </div>
                    <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "6px" }}>
                      <strong>本章主要冲突：</strong>{ch.conflict}
                    </div>
                    <div
                      style={{
                        backgroundColor: "#21262d",
                        padding: "6px 10px",
                        borderRadius: "4px",
                        fontSize: "12px",
                        color: "#e3b341",
                      }}
                    >
                      🪝 <strong>章末钩子 (Hook)：</strong>{ch.hook_text}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Footer Actions */}
        <div
          style={{
            padding: "14px 20px",
            borderTop: "1px solid #30363d",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            backgroundColor: "#0d1117",
          }}
        >
          <div>
            {step > 1 && (
              <button
                className="ghost"
                onClick={() => setStep((s) => (s - 1) as any)}
                disabled={analyzing || evaluatingFit || generatingBible || generatingPlan || submitting}
                style={{ padding: "8px 16px" }}
              >
                ← 上一步
              </button>
            )}
          </div>
          <div style={{ display: "flex", gap: "10px" }}>
            <button className="ghost" onClick={onClose} style={{ padding: "8px 16px" }}>
              取消
            </button>

            {step === 1 && (
              <button
                className="primary"
                onClick={handleRunAnalysis}
                disabled={analyzing || !ideaText.trim()}
                style={{ padding: "8px 20px" }}
              >
                {analyzing ? "AI 深度分析创意中..." : "下一步：智能立项分析 →"}
              </button>
            )}

            {step === 2 && (
              <button
                className="primary"
                onClick={handleGenerateBible}
                disabled={generatingBible}
                style={{ padding: "8px 20px" }}
              >
                {generatingBible ? "正在生成设定集与角色..." : "下一步：展开世界观与角色 →"}
              </button>
            )}

            {step === 3 && (
              <button
                className="primary"
                onClick={handleGeneratePlan}
                disabled={generatingPlan}
                style={{ padding: "8px 20px" }}
              >
                {generatingPlan ? "正在规划黄金三章与大纲..." : "下一步：生成黄金三章细纲 →"}
              </button>
            )}

            {step === 4 && (
              <button
                className="primary"
                onClick={handleComplete}
                disabled={submitting}
                style={{
                  padding: "8px 24px",
                  backgroundColor: "#238636",
                  borderColor: "#2ea043",
                  fontWeight: 600,
                }}
              >
                {submitting ? "正在写入数据库并初始化..." : "🚀 确认并立即建书 (开启创作)"}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
