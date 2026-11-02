import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, sendSetupStateBeacon } from "../api";
import type {
  BenchmarkWork,
  OnboardingAnalyzeResult,
  OnboardingBibleResult,
  OnboardingMarketFitResult,
  OnboardingPlanResult,
} from "../types";
import { Badge } from "./ui";


interface OnboardingPageProps {
  /** `null` 表示新建；有值表示回到这本「立项中」的书继续。 */
  projectId: string | null;
  /** 离开这个页面（返回书架）。保存由页面自己负责，不靠这个回调兜。 */
  onClose: () => void;
  onCreated: (projectId: string, firstChapterId: string) => void;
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

/** 记住"上次在写哪一本"，刷新或换页回来能直接回到那一步。 */
const ACTIVE_DRAFT_KEY = "noveldirector.draft";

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

export const OnboardingPage: React.FC<OnboardingPageProps> = ({
  projectId,
  onClose,
  onCreated,
}) => {
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);
  /**
   * 这份立项在服务端的 id。第一次真正改动时才创建——打开页面就建会在书架上
   * 留一本空书，比"少建一行"更让人困惑。
   */
  const draftIdRef = useRef<string | null>(null);
  const [draftId, setDraftId] = useState<string | null>(null);
  /** 攒起来还没发出去的改动；只含变化的键。 */
  const pendingRef = useRef<Record<string, unknown>>({});
  const timerRef = useRef<number | null>(null);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [savedAt, setSavedAt] = useState<number | null>(null);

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
    api.getBenchmarks().then((b) => {
      setBenchmarks(b);
      if (b.length > 0) setSelectedBenchmarkId(b[0].id);
    });
  }, []);

  // 回到一本「立项中」的书：所有产物都从 `projects.setup_state` 还原。
  useEffect(() => {
    if (!projectId) {
      draftIdRef.current = null;
      setDraftId(null);
      localStorage.removeItem(ACTIVE_DRAFT_KEY);
      setStep(1);
      setIdeaText(INSPIRATION_TEMPLATES[0].idea);
      setSelectedTitle("");
      setAnalysisResult(null);
      setMarketFitResult(null);
      setBibleResult(null);
      setPlanResult(null);
      setSaveState("idle");
      return;
    }
    let cancelled = false;
    api
      .getProject(projectId)
      .then(({ project }) => {
        if (cancelled) return;
        // 建完的书不该还能进建书页：那里的写接口只接受 planning，
        // 进来也只会是一个空白表单加一次 409。
        if (project.status !== "planning") {
          onClose();
          return;
        }
        const setup = (project.setup_state ?? {}) as {
          step?: number;
          drafts?: Record<string, unknown>;
        };
        const drafts = (setup.drafts ?? {}) as Record<string, unknown>;
        draftIdRef.current = projectId;
        setDraftId(projectId);
        localStorage.setItem(ACTIVE_DRAFT_KEY, projectId);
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
        setSaveState("saved");
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  /**
   * 当前值的镜像。保存发生在 await 之后，闭包里的 state 已经过期——之前
   * `persistProgress` 就是拿旧 `genrePrimary` 写库的，书名靠一次 patch 特判
   * 才没丢。保存只认这个 ref，不认闭包。
   */
  const latestRef = useRef({
    ideaText,
    platformId,
    genrePrimary,
    selectedTitle,
    lengthPreset,
    step,
  });
  useEffect(() => {
    latestRef.current = {
      ideaText,
      platformId,
      genrePrimary,
      selectedTitle,
      lengthPreset,
      step,
    };
  }, [ideaText, platformId, genrePrimary, selectedTitle, lengthPreset, step]);

  /** 第一次真正改动时才建行；id 由客户端生成，重试不会多出一本书。 */
  const ensureDraft = useCallback(async (): Promise<string | null> => {
    if (draftIdRef.current) return draftIdRef.current;
    const id = crypto.randomUUID();
    const created = await api.createOnboardingDraft({
      draft_id: id,
      seed_idea: latestRef.current.ideaText.trim() || "未命名立项",
      title: latestRef.current.selectedTitle || undefined,
      genre_primary: latestRef.current.genrePrimary || undefined,
      platform_id: latestRef.current.platformId || undefined,
      step: latestRef.current.step,
      drafts: {},
    });
    draftIdRef.current = created.id;
    setDraftId(created.id);
    localStorage.setItem(ACTIVE_DRAFT_KEY, created.id);
    // 把地址换成真实 id，但**不要**触发路由重挂载（那会丢掉刚填的内容）。
    window.history.replaceState(null, "", `#/onboarding/${created.id}`);
    return created.id;
  }, []);

  /**
   * 把攒下的改动发出去。只发变化的键，服务端按键合并——所以一次慢请求不会
   * 覆盖掉另一次刚写进去的产物。失败时把改动放回队列，等下一次重试。
   */
  const flush = useCallback(
    async (override?: { step?: number }): Promise<boolean> => {
      if (timerRef.current) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      const patch = pendingRef.current;
      pendingRef.current = {};
      const nextStep = override?.step ?? latestRef.current.step;
      if (Object.keys(patch).length === 0 && override?.step === undefined) return true;
      setSaveState("saving");
      try {
        const id = await ensureDraft();
        if (!id) throw new Error("draft id unavailable");
        await api.saveSetupState(id, {
          step: nextStep,
          drafts: patch,
          title: latestRef.current.selectedTitle || undefined,
        });
        setSaveState("saved");
        setSavedAt(Date.now());
        return true;
      } catch {
        pendingRef.current = { ...patch, ...pendingRef.current };
        setSaveState("error");
        return false;
      }
    },
    [ensureDraft],
  );

  const queueSave = useCallback(
    (patch: Record<string, unknown>) => {
      pendingRef.current = { ...pendingRef.current, ...patch };
      if (timerRef.current) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => {
        void flush();
      }, 600);
    },
    [flush],
  );

  const persistNow = async (patch: Record<string, unknown>, nextStep: number) => {
    pendingRef.current = { ...pendingRef.current, ...patch };
    return flush({ step: nextStep });
  };

  async function handleExit() {
    const ok = await flush();
    if (!ok && !window.confirm("有改动没能保存到服务器，仍要离开吗？")) return;
    onClose();
  }

  /**
   * 后退键和关标签页不会走 handleExit，组件直接销毁。这里补最后一发，
   * 否则"刚打完字就按后退"这 600ms 的窗口仍然会丢。
   */
  useEffect(() => {
    const flushOnLeave = () => {
      const patch = pendingRef.current;
      const id = draftIdRef.current;
      if (!id || Object.keys(patch).length === 0) return;
      pendingRef.current = {};
      sendSetupStateBeacon(id, {
        step: latestRef.current.step,
        drafts: patch,
        title: latestRef.current.selectedTitle || undefined,
      });
    };
    window.addEventListener("beforeunload", flushOnLeave);
    return () => {
      window.removeEventListener("beforeunload", flushOnLeave);
      flushOnLeave();
    };
  }, []);

  // Step 1 -> 2: Run Analysis & Fit
  const handleRunAnalysis = async () => {
    setAnalyzing(true);
    setError(null);
    const idea = ideaText;
    const genre = genrePrimary;
    const platform = platformId;
    try {
      const res = await api.analyzeIdea({
        idea,
        genre_primary: genre,
        platform_id: platform,
      });
      const title = res.titles[0] || "我的小说";
      const nextGenre = res.suggested_genre || genre;
      const nextPlatform = res.suggested_platform || platform;
      setAnalysisResult(res);
      setSelectedTitle(title);
      setGenrePrimary(nextGenre);
      setPlatformId(nextPlatform);

      // 分析一回来就落盘。后面商业对标失败不该把这份等了十几秒的成果
      // 一起带走——以前两者共用一个 try，失败就什么都没存。
      await persistNow(
        { analysis: res, title, idea, genre_primary: nextGenre, platform_id: nextPlatform },
        2,
      );
      setStep(2);

      setEvaluatingFit(true);
      try {
        const fit = await api.evaluateMarketFit({
          idea_summary: idea,
          genre_primary: nextGenre,
          platform_id: nextPlatform,
          benchmark_work_id: selectedBenchmarkId || undefined,
        });
        setMarketFitResult(fit);
        await persistNow({ market_fit: fit }, 2);
      } catch (err: any) {
        // 分析已经在第 2 步了，这里只是对标没出来；作者可以就地重算。
        setError(err?.message || "商业对标生成失败，可在本页重试");
      }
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
      await persistNow({ market_fit: fit }, step);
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
      // 先写库再换步：否则界面停在第 3 步、库里还在第 2 步，关窗就退回。
      await persistNow({ bible: res }, 3);
      setStep(3);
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
        project_id: draftIdRef.current,
      });
      setPlanResult(res);
      await persistNow({ plan: res, length_preset: lengthPreset }, 4);
      setStep(4);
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
        project_id: draftIdRef.current,
        selling_points: analysisResult.selling_points,
        length_preset: lengthPreset,
      });
      draftIdRef.current = null;
      localStorage.removeItem(ACTIVE_DRAFT_KEY);
      onCreated(res.project_id, res.first_chapter_id);
      onClose();
    } catch (err: any) {
      setError(err?.message || "建书实例化入库失败");
    } finally {
      setSubmitting(false);
    }
  };

  const canVisit = (n: number) =>
    n === 1 ||
    (n === 2 && !!analysisResult) ||
    (n === 3 && !!bibleResult) ||
    (n === 4 && !!planResult);

  const STEPS = [
    {
      num: 1,
      title: "核心创意",
      hint: "想法与题材",
      // 左栏用短标签（窄），内容区顶部用完整名字 + 一句说明。名字沿用改造前
      // 面包屑里的写法，别让「核心创意解析」这类信息在改成页面后丢掉。
      heading: "1. 核心创意解析",
      desc: "选一个模板快速开始，或直接写下你的脑洞。系统会据此解析题材、主角与核心爽点。",
    },
    {
      num: 2,
      title: "商业对标",
      hint: "节奏与毒点",
      heading: "2. 商业对标与节奏",
      desc: "对标同类爆款，看看这个想法在目标平台上站不站得住，以及前三章该用什么节奏。",
    },
    {
      num: 3,
      title: "世界观与角色",
      hint: "设定集",
      heading: "3. 世界观与角色集",
      desc: "把设定和人物立起来——后面每一章都从这份设定出发，改它比改正文便宜得多。",
    },
    {
      num: 4,
      title: "黄金三章",
      hint: "细纲与建书",
      heading: "4. 黄金三章规划",
      desc: "生成前三章的细纲与分镜，确认无误后正式建书。",
    },
  ];

  const currentStep = STEPS.find((s) => s.num === step) ?? STEPS[0];

  const saveLabel =
    saveState === "saving"
      ? "保存中…"
      : saveState === "error"
        ? "未保存，正在重试"
        : savedAt
          ? `已保存 · ${new Date(savedAt).toLocaleTimeString("zh-CN", {
              hour: "2-digit",
              minute: "2-digit",
            })}`
          : draftId
            ? "已保存"
            : "改动会自动保存";

  return (
    <div className="onboarding-page">
      <header className="onboarding-head">
        <button className="ghost" onClick={handleExit}>
          ← 书架
        </button>
        <div className="onboarding-head-title">
          <h2>{selectedTitle || "新的立项"}</h2>
          <Badge tone="accent">
            {planResult ? "立项中 · 待建书" : `立项中 · 第 ${step} 步`}
          </Badge>
        </div>
        <span className={`onboarding-save is-${saveState}`}>
          <i />
          {saveLabel}
        </span>
      </header>

      <div className="onboarding-body">
        <nav className="onboarding-rail">
          {STEPS.map((s) => {
            const reachable = canVisit(s.num);
            const done = s.num < step && canVisit(s.num + 1);
            return (
              <button
                key={s.num}
                className={`onboarding-step ${step === s.num ? "is-current" : ""} ${
                  done ? "is-done" : ""
                }`}
                onClick={() => reachable && setStep(s.num as 1 | 2 | 3 | 4)}
                disabled={!reachable}
                title={reachable ? "回看这一步（不会重新生成）" : "先完成前面的步骤"}
              >
                <span className="onboarding-step-num">{done ? "✓" : s.num}</span>
                <span className="onboarding-step-text">
                  <b>{s.title}</b>
                  <em>{s.hint}</em>
                </span>
              </button>
            );
          })}
          <p className="onboarding-rail-note">
            随时可以离开，进度会自己保存；回看不会重新生成。
          </p>
        </nav>

        <div className="onboarding-main">
          <div className="onboarding-content">
          {/* 内容区顶部标题。改成页面布局后步骤名搬到了左栏，内容区一进来
              就是「💡 快速灵感模板」，看起来像少了一截。这里补回完整名字 +
              一句说明，与左栏的短标签不重复。 */}
          <div className="onboarding-content-head">
            <h3>{currentStep.heading}</h3>
            <p>{currentStep.desc}</p>
          </div>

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
                        queueSave({
                          idea: tmpl.idea,
                          genre_primary: tmpl.genre,
                          platform_id: tmpl.platform,
                        });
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
                  onChange={(e) => {
                    setIdeaText(e.target.value);
                    queueSave({ idea: e.target.value });
                  }}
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
                    onChange={(e) => {
                      setPlatformId(e.target.value);
                      queueSave({ platform_id: e.target.value });
                    }}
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
                    onChange={(e) => {
                      setGenrePrimary(e.target.value);
                      queueSave({ genre_primary: e.target.value });
                    }}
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
          {step === 2 && analysisResult && (
            <div>
              <div style={{ marginBottom: "16px" }}>
                <label style={{ display: "block", marginBottom: "6px", fontWeight: 600, color: "#f0f6fc" }}>
                  📚 备选爆款书名推荐（点击选中）：
                </label>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
                  {analysisResult.titles.map((t) => (
                    <button
                      key={t}
                      onClick={() => {
                        setSelectedTitle(t);
                        queueSave({ title: t });
                      }}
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
              {!marketFitResult && (
                <div className="check-banner check-warn" style={{ marginBottom: "16px" }}>
                  <b>商业对标还没生成</b>
                  <span>
                    创意分析已经保存好了，只是这一步的模型调用失败了。重算一次不会影响已有的分析结果。
                  </span>
                  <button
                    className="ghost"
                    onClick={() => handleRegenerateFit(selectedBenchmarkId || undefined)}
                    disabled={fitBusy}
                    style={{ marginTop: "8px" }}
                  >
                    {fitBusy ? "重算中…" : "重新生成商业对标"}
                  </button>
                </div>
              )}
              {marketFitResult && (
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
                    <b>⚠️ 当前是模拟模式（provider=fake）</b>
                    <span>
                      没有真实模型在跑，以下是按「{genrePrimary}」题材内置的通用节奏模板，
                      <b>不是针对这本书的判断</b>。分数留空即为这个原因。切到真实模型后
                      会自动重新生成；真实模型答不好时不会退回模板，而是提示你重试。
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
              )}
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
                        onClick={() => {
                          setLengthPreset(preset.value);
                          queueSave({ length_preset: preset.value });
                        }}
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
            <button className="ghost" onClick={handleExit} style={{ padding: "8px 16px" }}>
              返回书架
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
    </div>
  );
};
