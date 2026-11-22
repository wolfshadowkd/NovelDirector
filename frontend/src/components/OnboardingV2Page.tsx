import { useCallback, useEffect, useRef, useState } from "react";
import { api, sendSetupStateBeacon } from "../api";
import type {
  AnchorOption,
  ArchitectureDocument,
  BibleDeltaPatch,
  ContractDocument,
  GenesisDocument,
  NovelBibleV0,
  OnboardingPlanResult,
  OpeningConditionsDocument,
  OpeningStyle,
  POVMode,
  StoryContractV2,
  StoryKernel,
  StoryScale,
  AuditReport,
  DocumentVersionEnvelope,
  ProjectDocPointer,
} from "../types";
import { Badge, Empty, errorText, Spinner } from "./ui";
import { ArchitectureCard, isArchitectureDocument } from "./ArchitectureCard";
import { BibleCard } from "./BibleCard";
import { ContractCard, isContractV2 } from "./ContractCard";
import { DocumentVersionHeader } from "./DocumentVersionHeader";
import { GenesisCard, isGenesisDocument } from "./GenesisCard";
import { KernelEditor } from "./KernelEditor";
import {
  OpeningConditionsCard,
  anchorConfirmed,
  applyAnchorConfirmation,
} from "./OpeningConditionsCard";

/**
 * 开书五步：Kernel → Bible → Genesis → Contract → Planning & Finalize。
 *
 * 契约在前，规划在后：
 * 1. 内核确认后写 `project_snapshots`；
 * 2. 圣经确认后写 `story_bibles` 新版本；
 * 3. 初始状态冻结 Genesis v2.0；
 * 4. 创作契约编译时间线禁区、剧透锁与角色防 OOC 红线；
 * 5. 架构与细纲规划，完成后自动执行 Bible Sync 并升级结构性契约，建书进导演台。
 */

const normalizeStoryScale = (val: unknown): StoryScale => {
  if (val === "short" || val === "short_1_5w") return "short_1_5w";
  if (val === "novella_5_15w") return "novella_5_15w";
  if (val === "medium" || val === "medium_15_50w") return "medium_15_50w";
  if (val === "long" || val === "long_50w_plus") return "long_50w_plus";
  return "long_50w_plus";
};

const normalizeOpeningStyle = (val: unknown): OpeningStyle => {
  if (val === "chronological" || val === "chronological_from_zero") return "chronological_from_zero";
  if (val === "in_medias_res" || val === "crisis_in_medias_res") return "crisis_in_medias_res";
  if (val === "flashback" || val === "flashback_suspense") return "flashback_suspense";
  return "auto";
};

type Gate = 1 | 2 | 3 | 4 | 5 | 6;

type LengthPreset = "compact" | "standard" | "rich";

const PLATFORM_CREATION_DEFAULTS: Record<
  string,
  {
    storyScale: StoryScale;
    wordCountTarget: number;
    chapterWordTarget: number;
    povMode: POVMode;
    openingStyle: OpeningStyle;
  }
> = {
  fanqie: {
    storyScale: "long_50w_plus",
    wordCountTarget: 500000,
    chapterWordTarget: 2000,
    povMode: "third_limited",
    openingStyle: "auto",
  },
  qidian: {
    storyScale: "long_50w_plus",
    wordCountTarget: 800000,
    chapterWordTarget: 2500,
    povMode: "third_limited",
    openingStyle: "auto",
  },
  faloo: {
    storyScale: "long_50w_plus",
    wordCountTarget: 600000,
    chapterWordTarget: 2000,
    povMode: "third_limited",
    openingStyle: "crisis_in_medias_res",
  },
  jjwxc: {
    storyScale: "medium_15_50w",
    wordCountTarget: 300000,
    chapterWordTarget: 3000,
    povMode: "third_limited",
    openingStyle: "auto",
  },
  zhihu: {
    storyScale: "short_1_5w",
    wordCountTarget: 30000,
    chapterWordTarget: 4000,
    povMode: "first_person",
    openingStyle: "crisis_in_medias_res",
  },
};

const STEPS: {
  num: Gate;
  title: string;
  hint: string;
  heading: string;
  desc: string;
}[] = [
  {
    num: 1,
    title: "小说设定",
    hint: "创意与控制配置",
    heading: "1. 小说设定（基础创意与创作控制）",
    desc: "设定故事脑洞创意、创作硬约束、投放平台、题材类型以及人称视角、体量规划与开局切入偏好。",
  },
  {
    num: 2,
    title: "故事内核",
    hint: "这本书是谁",
    heading: "2. 故事内核 (Story Kernel)",
    desc: "基于小说设定提炼全书核心事实、主角行动目标与动机、核心矛盾、叙事引擎、读者承诺与戏剧回报。确认后进入世界圣经。",
  },
  {
    num: 3,
    title: "世界圣经",
    hint: "设定集",
    heading: "3. 世界圣经 (Novel Bible)",
    desc: "按已确认的内核展开世界与人物（背景、规则、道具、势力、人物与谜题边界）。确认后进入开局状态设计。",
  },
  {
    num: 4,
    title: "初始状态",
    hint: "锚点与基线",
    heading: "4. 初始状态（开局锚点 + Genesis v2.0）",
    desc: "先排时间轴并选定开局切入点（Step 4A），再生成纯值初始世界基线（Step 4B，唯一真相源）。",
  },
  {
    num: 5,
    title: "创作契约",
    hint: "硬门禁与防OOC",
    heading: "5. 创作契约（Story Contract v2.0）",
    desc: "将世界圣经与初始状态编译为时间线禁区、剧透锁与规则上限等硬约束，并提炼角色防 OOC 红线与文风防线。契约在规划之前锁定，为后续细纲把关。",
  },
  {
    num: 6,
    title: "规划与建书",
    hint: "战略架构与章节路标",
    heading: "6. 战略架构、章节路标与建书",
    desc: "推演全书因果链、单元剧情弧与章节必达路标（Blueprint v3.0）。规划完成后自动受控增量同步圣经，并确定性初始化运行时状态机进入导演台。",
  },
];

function isKernelDocument(value: unknown): value is StoryKernel {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return [
    "story_identity",
    "protagonist_core",
    "narrative_engine",
    "reader_promise",
    "creative_boundaries",
  ].every((key) => !!record[key] && typeof record[key] === "object");
}

function isContractDocument(value: unknown): value is ContractDocument {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  if (typeof record.contract_version !== "string" || !Array.isArray(record.rules)) {
    return false;
  }
  // 每条规则都必须已经是**文档形状**（`statement` 是正文）。
  // 旧编译产物是 `rule_description` + 结构化 `scope`：收下它只会得到一张
  // 正文全空的契约卡（甚至把整页渲染打崩），不如当作「还没编译」让作者重编。
  return record.rules.every((rule) => {
    if (!rule || typeof rule !== "object") return false;
    const item = rule as Record<string, unknown>;
    return typeof item.statement === "string" && typeof item.scope === "string";
  });
}

function isOpeningConditionsDocument(value: unknown): value is OpeningConditionsDocument {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return !!record.opening_anchor && typeof record.opening_anchor === "object";
}

export interface OnboardingV2PageProps {
  /** `null` 表示新建；有值表示回到这本「立项中」的书继续。 */
  projectId: string | null;
  onClose: () => void;
  onCreated: (projectId: string, firstChapterId: string) => void;
}

export function OnboardingV2Page({ projectId, onClose, onCreated }: OnboardingV2PageProps) {
  const [gate, setGate] = useState<Gate>(1);
  const [draftId, setDraftId] = useState<string | null>(projectId);
  const draftIdRef = useRef<string | null>(projectId);

  const [ideaText, setIdeaText] = useState("");
  const [platformId, setPlatformId] = useState("fanqie");
  const [genrePrimary, setGenrePrimary] = useState("");
  const [constraints, setConstraints] = useState("");
  const [lengthPreset, setLengthPreset] = useState<LengthPreset>("standard");
  const [povMode, setPovMode] = useState<POVMode>("third_limited");
  const [storyScale, setStoryScale] = useState<StoryScale>("long_50w_plus");
  const [wordCountTarget, setWordCountTarget] = useState<number>(500000);
  const [chapterWordTarget, setChapterWordTarget] = useState<number>(2000);
  const [openingStyle, setOpeningStyle] = useState<OpeningStyle>("auto");

  const [kernel, setKernel] = useState<StoryKernel | null>(null);
  const [kernelProblems, setKernelProblems] = useState<string[]>([]);
  const [bible, setBible] = useState<NovelBibleV0 | null>(null);
  const [opening, setOpening] = useState<OpeningConditionsDocument | null>(null);
  const [openingProblems, setOpeningProblems] = useState<Array<{ field?: string; issue: string }>>([]);
  const [genesis, setGenesis] = useState<GenesisDocument | null>(null);
  const [genesisProblems, setGenesisProblems] = useState<Array<{ field?: string; issue: string }>>([]);
  const [architecture, setArchitecture] = useState<ArchitectureDocument | null>(null);
  const [architectureProblems, setArchitectureProblems] = useState<Array<{ field?: string; issue: string }>>([]);
  const [plan, setPlan] = useState<OnboardingPlanResult | null>(null);
  const [baselineContract, setBaselineContract] = useState<StoryContractV2 | null>(null);
  const [contractProblems, setContractProblems] = useState<string[]>([]);
  const [structuralContract, setStructuralContract] = useState<StoryContractV2 | ContractDocument | null>(null);
  const [syncedBible, setSyncedBible] = useState<Record<string, unknown> | null>(null);
  const [biblePatch, setBiblePatch] = useState<BibleDeltaPatch | null>(null);

  /** 每道门是否已经由服务端确认过。生成完成 != 通过。 */
  const [gateDone, setGateDone] = useState<Record<Gate, boolean>>({
    1: false,
    2: false,
    3: false,
    4: false,
    5: false,
    6: false,
  });

  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [savedAt, setSavedAt] = useState<number | null>(null);

  // 文档信封与版本状态
  const [kernelEnvelope, setKernelEnvelope] = useState<DocumentVersionEnvelope | null>(null);
  const [kernelPointer, setKernelPointer] = useState<ProjectDocPointer | null>(null);
  const [kernelAudit, setKernelAudit] = useState<AuditReport | null>(null);
  const [isAuditingKernel, setIsAuditingKernel] = useState(false);

  const [bibleEnvelope, setBibleEnvelope] = useState<DocumentVersionEnvelope | null>(null);
  const [biblePointer, setBiblePointer] = useState<ProjectDocPointer | null>(null);
  const [bibleAudit, setBibleAudit] = useState<AuditReport | null>(null);
  const [isAuditingBible, setIsAuditingBible] = useState(false);

  const refreshKernelEnvelope = useCallback(async () => {
    const id = draftIdRef.current;
    if (!id) return;
    try {
      const res = await api.getDocumentEnvelope(id, "kernel");
      setKernelEnvelope(res.envelope);
      setKernelPointer(res.pointer);
      if (res.envelope?.data && isKernelDocument(res.envelope.data)) {
        setKernel(res.envelope.data as StoryKernel);
      }
    } catch {
      // ignore
    }
  }, []);

  const refreshBibleEnvelope = useCallback(async () => {
    const id = draftIdRef.current;
    if (!id) return;
    try {
      const res = await api.getDocumentEnvelope(id, "bible");
      setBibleEnvelope(res.envelope);
      setBiblePointer(res.pointer);
      if (res.envelope?.data) {
        setBible(res.envelope.data as NovelBibleV0);
      }
    } catch {
      // ignore
    }
  }, []);

  const handleAuditKernel = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    setIsAuditingKernel(true);
    try {
      const rep = await api.auditDocument(id, "kernel");
      setKernelAudit(rep);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsAuditingKernel(false);
    }
  };

  const handleDiscardKernelDraft = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    if (!window.confirm("确定要放弃当前的草稿修改并还原到已定稿版本吗？")) return;
    try {
      await api.discardDocumentDraft(id, "kernel");
      await refreshKernelEnvelope();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const handleAuditBible = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    setIsAuditingBible(true);
    try {
      const rep = await api.auditDocument(id, "bible");
      setBibleAudit(rep);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsAuditingBible(false);
    }
  };

  const handleDiscardBibleDraft = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    if (!window.confirm("确定要放弃当前的草稿修改并还原到已定稿版本吗？")) return;
    try {
      await api.discardDocumentDraft(id, "bible");
      await refreshBibleEnvelope();
    } catch (e) {
      setError(errorText(e));
    }
  };

  // -----------------------------------------------------------------------
  // 载入已有立项：本地草稿 + 服务端四道门状态
  // -----------------------------------------------------------------------
  useEffect(() => {
    if (!projectId) {
      draftIdRef.current = null;
      setDraftId(null);
      return;
    }
    let cancelled = false;
    draftIdRef.current = projectId;
    setDraftId(projectId);
    setLoading(true);
    Promise.all([api.getProject(projectId), api.getArchitectureOnboarding(projectId)])
      .then(([detail, state]) => {
        if (cancelled) return;
        const setup = (detail.project.setup_state ?? {}) as {
          step?: number;
          drafts?: Record<string, unknown>;
        };
        const drafts = (setup.drafts ?? {}) as Record<string, unknown>;
        if (typeof drafts.idea === "string") setIdeaText(drafts.idea);
        if (typeof drafts.platform_id === "string") setPlatformId(drafts.platform_id);
        if (typeof drafts.genre_primary === "string") setGenrePrimary(drafts.genre_primary);
        if (typeof drafts.constraints === "string") setConstraints(drafts.constraints);
        if (
          drafts.length_preset === "compact" ||
          drafts.length_preset === "standard" ||
          drafts.length_preset === "rich"
        ) {
          setLengthPreset(drafts.length_preset);
        }
        if (detail.project.pov_mode) setPovMode(detail.project.pov_mode as POVMode);
        if (detail.project.story_scale) setStoryScale(normalizeStoryScale(detail.project.story_scale));
        if (detail.project.word_count_target) setWordCountTarget(Number(detail.project.word_count_target));
        if (detail.project.chapter_word_target) setChapterWordTarget(Number(detail.project.chapter_word_target));
        if (detail.project.opening_style) setOpeningStyle(normalizeOpeningStyle(detail.project.opening_style));

        if (drafts.pov_mode) setPovMode(drafts.pov_mode as POVMode);
        if (drafts.story_scale) setStoryScale(normalizeStoryScale(drafts.story_scale));
        if (typeof drafts.word_count_target === "number") setWordCountTarget(drafts.word_count_target);
        if (typeof drafts.chapter_word_target === "number") setChapterWordTarget(drafts.chapter_word_target);
        if (drafts.opening_style) setOpeningStyle(normalizeOpeningStyle(drafts.opening_style));
        if (isKernelDocument(drafts.kernel)) setKernel(drafts.kernel);
        if (drafts.bible) setBible(drafts.bible as NovelBibleV0);
        if (isContractV2(drafts.contract)) {
          setBaselineContract(drafts.contract);
          if (drafts.contract.contract_stage === "structural") {
            setStructuralContract(drafts.contract);
          }
        } else if (isContractDocument(drafts.contract)) {
          setStructuralContract(drafts.contract);
        }
        if (drafts.synced_bible) setSyncedBible(drafts.synced_bible as Record<string, unknown>);
        if (drafts.bible_patch) setBiblePatch(drafts.bible_patch as BibleDeltaPatch);
        if (isOpeningConditionsDocument(drafts.opening_conditions)) {
          setOpening(drafts.opening_conditions);
        }
        if (isGenesisDocument(drafts.genesis)) setGenesis(drafts.genesis);
        if (isArchitectureDocument(drafts.architecture)) setArchitecture(drafts.architecture);
        if (drafts.plan) setPlan(drafts.plan as OnboardingPlanResult);

        const steps = state.steps as Record<string, { done?: boolean }>;
        const hasKernel = isKernelDocument(drafts.kernel);
        setGateDone({
          1: Boolean(drafts.idea || state.project.seed_idea || hasKernel),
          2: steps.kernel?.done ?? false,
          3: steps.bible?.done ?? false,
          4: steps.genesis?.done ?? false,
          5: steps.contract?.done ?? Boolean(drafts.contract_confirmed),
          6: steps.planning?.done ?? false,
        });
        const next = state.next_step;
        setGate(
          next === "bible"
            ? 3
            : next === "genesis"
              ? 4
              : next === "contract"
                ? 5
                : next === "planning"
                  ? 6
                  : next === null
                    ? 6
                    : hasKernel
                      ? 2
                      : 1,
        );
        if (!state.project.genre_primary && typeof drafts.genre_primary === "string") {
          setGenrePrimary(drafts.genre_primary);
        }
        refreshKernelEnvelope();
        refreshBibleEnvelope();
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  /** 第一次真正改动时才建行；id 由客户端生成，重试不会多出一本书。 */
  const ensureDraft = useCallback(async (): Promise<string> => {
    if (draftIdRef.current) return draftIdRef.current;
    const id = crypto.randomUUID();
    const created = await api.createOnboardingDraft({
      draft_id: id,
      seed_idea: ideaText.trim() || "未命名立项",
      genre_primary: genrePrimary || undefined,
      platform_id: platformId || undefined,
      step: 1,
      drafts: {},
      pov_mode: povMode,
      story_scale: storyScale,
      chapter_word_target: chapterWordTarget,
      word_count_target: wordCountTarget,
      opening_style: openingStyle,
    });
    draftIdRef.current = created.id;
    setDraftId(created.id);
    localStorage.setItem("noveldirector.active-draft", created.id);
    window.history.replaceState(null, "", `#/onboarding/${created.id}`);
    return created.id;
  }, [
    ideaText,
    genrePrimary,
    platformId,
    povMode,
    storyScale,
    chapterWordTarget,
    wordCountTarget,
    openingStyle,
  ]);

  const persist = useCallback(
    async (drafts: Record<string, unknown>, step: number) => {
      setSaveState("saving");
      try {
        const id = await ensureDraft();
        await api.saveSetupState(id, { step, drafts });
        setSaveState("saved");
        setSavedAt(Date.now());
      } catch {
        // 草稿保存失败不阻断创作：真正的权威文档走各自的确认接口。
        setSaveState("error");
      }
    },
    [ensureDraft],
  );

  const busyRef = useRef<string | null>(null);

  const run = async (label: string, fn: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = label;
    setBusy(label);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(errorText(err));
    } finally {
      busyRef.current = null;
      setBusy(null);
    }
  };

  // 输入类字段的自动保存：只在草稿已经存在后落盘，避免「刚打个字就多一本书」。
  useEffect(() => {
    if (!draftIdRef.current) return;
    const timer = window.setTimeout(() => {
      void persist(
        {
          idea: ideaText,
          constraints,
          platform_id: platformId,
          genre_primary: genrePrimary,
          length_preset: lengthPreset,
          pov_mode: povMode,
          story_scale: storyScale,
          chapter_word_target: chapterWordTarget,
          word_count_target: wordCountTarget,
          opening_style: openingStyle,
        },
        gate,
      );
    }, 800);
    return () => window.clearTimeout(timer);
  }, [
    ideaText,
    constraints,
    platformId,
    genrePrimary,
    lengthPreset,
    povMode,
    storyScale,
    chapterWordTarget,
    wordCountTarget,
    openingStyle,
    gate,
    persist,
  ]);

  /** 后退键 / 关标签页不会走退出按钮，补最后一发草稿。 */
  useEffect(() => {
    const flushOnLeave = () => {
      const id = draftIdRef.current;
      if (!id) return;
      sendSetupStateBeacon(id, {
        step: gate,
        drafts: {
          idea: ideaText,
          constraints,
          platform_id: platformId,
          genre_primary: genrePrimary,
          length_preset: lengthPreset,
          pov_mode: povMode,
          story_scale: storyScale,
          chapter_word_target: chapterWordTarget,
          word_count_target: wordCountTarget,
          opening_style: openingStyle,
        },
      });
    };
    window.addEventListener("beforeunload", flushOnLeave);
    return () => window.removeEventListener("beforeunload", flushOnLeave);
  }, [
    gate,
    ideaText,
    constraints,
    platformId,
    genrePrimary,
    lengthPreset,
    povMode,
    storyScale,
    chapterWordTarget,
    wordCountTarget,
    openingStyle,
  ]);

  const handlePlatformChange = (pId: string) => {
    setPlatformId(pId);
    const def = PLATFORM_CREATION_DEFAULTS[pId];
    if (def) {
      setStoryScale(def.storyScale);
      setWordCountTarget(def.wordCountTarget);
      setChapterWordTarget(def.chapterWordTarget);
      setPovMode(def.povMode);
      setOpeningStyle(def.openingStyle);
    }
  };

  const handleExit = async () => {
    if (draftIdRef.current) {
      await persist(
        {
          idea: ideaText,
          constraints,
          platform_id: platformId,
          genre_primary: genrePrimary,
          length_preset: lengthPreset,
          pov_mode: povMode,
          story_scale: storyScale,
          chapter_word_target: chapterWordTarget,
          word_count_target: wordCountTarget,
          opening_style: openingStyle,
        },
        gate,
      );
    }
    onClose();
  };

  // -----------------------------------------------------------------------
  // Gate 1：内核
  // -----------------------------------------------------------------------
  const generateKernel = () =>
    run("kernel", async () => {
      if (!ideaText.trim()) throw new Error("先写下故事创意：内核需要原始输入。");
      const id = await ensureDraft();
      // 原始创意直接进内核：中间不再有独立的「创意解析」节点。
      const res = await api.proposeKernel(id, {
        original_idea: ideaText,
        user_preferences: { genre_primary: genrePrimary, platform_id: platformId },
        user_constraints: constraints,
      });
      setKernel(res.kernel);
      setKernelProblems(
        (Array.isArray(res.problems) ? res.problems : []).map((p) =>
          typeof p === "string" ? p : p?.message ?? "",
        ),
      );
      const generatedTitle = res.kernel?.story_identity?.title?.trim();
      await persist({ kernel: res.kernel }, 2);
      if (generatedTitle) {
        await api.saveSetupState(id, { title: generatedTitle });
      }
      await api.resetDocumentDraft(id, "kernel", res.kernel as unknown as Record<string, any>);
      setKernelAudit(null);
      setGateDone((prev) => ({ ...prev, 1: true, 2: false }));
      await refreshKernelEnvelope();
      setGate(2);
    });

  const confirmKernel = () =>
    run("confirm-kernel", async () => {
      if (!kernel) throw new Error("还没有内核可以确认。");
      const id = await ensureDraft();
      // 1. 语义审计与冲突防线
      if (kernelPointer) {
        setIsAuditingKernel(true);
        try {
          const audit = await api.auditDocument(id, "kernel");
          setKernelAudit(audit);
          if (audit.blocking_conflicts.length > 0) {
            throw new Error(`存在阻塞冲突，必须修正后才能确认：\n${audit.blocking_conflicts.map((c) => c.issue).join("\n")}`);
          }
          if (audit.warnings.length > 0) {
            const proceed = window.confirm(`检测到提醒项：\n${audit.warnings.map((w) => w.issue).join("\n")}\n\n是否继续确认？`);
            if (!proceed) return;
          }
        } finally {
          setIsAuditingKernel(false);
        }
        await api.confirmDocument(id, "kernel", kernelPointer.working_version, true);
      }
      const res = await api.confirmArchitectureKernel(id, {
        kernel: kernel as unknown as Record<string, unknown>,
      });
      // 确认会把 proposed 批量升级为 confirmed；用服务端返回的那份覆盖本地状态，
      // 否则界面还挂着「待确认」，作者会以为确认没生效。
      const confirmed = (res as { kernel?: StoryKernel }).kernel;
      if (confirmed) setKernel(confirmed);
      setGateDone((prev) => ({ ...prev, 2: true }));
      setGate(3);
      await persist({ kernel: confirmed ?? kernel }, 3);
      await refreshKernelEnvelope();
    });

  // -----------------------------------------------------------------------
  // Gate 2：圣经
  // -----------------------------------------------------------------------
  const generateBible = () =>
    run("bible", async () => {
      if (!kernel) throw new Error("先确认内核：设定要按身份长出来。");
      const id = await ensureDraft();
      const res = await api.proposeBible(id, {
        kernel: kernel as unknown as Record<string, unknown>,
      });
      const bibleData = (res as any)?.bible ?? res;
      setBible(bibleData);
      await persist({ bible: bibleData }, 3);
      await api.resetDocumentDraft(id, "bible", bibleData as unknown as Record<string, any>);
      setBibleAudit(null);
      setGateDone((prev) => ({ ...prev, 3: false }));
      await refreshBibleEnvelope();
    });

  const confirmBible = () =>
    run("confirm-bible", async () => {
      if (!bible) throw new Error("还没有圣经可以确认。");
      const id = await ensureDraft();
      if (biblePointer) {
        setIsAuditingBible(true);
        try {
          const audit = await api.auditDocument(id, "bible");
          setBibleAudit(audit);
          if (audit.blocking_conflicts.length > 0) {
            throw new Error(`存在阻塞冲突，必须修正后才能确认：\n${audit.blocking_conflicts.map((c) => c.issue).join("\n")}`);
          }
          if (audit.warnings.length > 0) {
            const proceed = window.confirm(`检测到提醒项：\n${audit.warnings.map((w) => w.issue).join("\n")}\n\n是否继续确认？`);
            if (!proceed) return;
          }
        } finally {
          setIsAuditingBible(false);
        }
        await api.confirmDocument(id, "bible", biblePointer.working_version, true);
      }
      await api.confirmArchitectureBible(
        id,
        bible as unknown as Record<string, unknown>,
        "开书第二步：作者确认世界圣经",
      );
      setGateDone((prev) => ({ ...prev, 3: true }));
      setGate(4);
      await persist({ bible }, 4);
      await refreshBibleEnvelope();
    });

  // -----------------------------------------------------------------------
  // Gate 4：初始状态（Step 4A 锚点提案 + Step 4B Genesis v2.0）
  // -----------------------------------------------------------------------
  const proposeOpening = (anchorChoice?: string) =>
    run("opening", async () => {
      if (!kernel || !bible) throw new Error("先确认内核与圣经。");
      const id = await ensureDraft();
      const res = await api.draftArchitectureOpening(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        opening_preferences: [],
        anchor_choice: anchorChoice ?? null,
      });
      const document = res.document;
      setOpening(document);
      setOpeningProblems(
        (Array.isArray(res.problems) ? res.problems : []).map((p) =>
          typeof p === "string" ? { issue: p } : { field: p?.field, issue: p?.issue ?? "" },
        ),
      );
      await persist({ opening_conditions: document }, 4);
    });

  const confirmAnchor = (chosen?: AnchorOption) => {
    if (!opening) return;
    const next = applyAnchorConfirmation(opening, chosen);
    setOpening(next);
    setOpeningProblems([]);
    void persist({ opening_conditions: next }, 4);
  };

  const unlockAnchor = () => {
    if (!opening) return;
    const next: OpeningConditionsDocument = {
      ...opening,
      opening_anchor: {
        relative_position: { value: null, status: "proposed", source: null },
        description: { value: null, status: "proposed", source: null },
      },
    };
    setOpening(next);
    void persist({ opening_conditions: next }, 4);
  };

  const generateGenesis = () =>
    run("genesis", async () => {
      if (!kernel || !bible) throw new Error("先确认内核与圣经。");
      if (!opening || !anchorConfirmed(opening)) {
        throw new Error("开局切入点还没锁定：请先在上方 Step 3A 选定并锁定开局时刻。");
      }
      const id = await ensureDraft();
      const options = opening.anchor_options ?? [];
      const confirmedLabel = opening.opening_anchor?.relative_position?.value;
      const chosen = (confirmedLabel ? options.find((o) => o.label === confirmedLabel) : null)
        ?? options.find((o) => o.is_recommended)
        ?? options[0];
      const selectedAnchor = chosen
        ? {
            option_id: chosen.option_id,
            label: chosen.label,
            opening_scene_preview: chosen.opening_scene_preview,
            occurred_events: chosen.occurred_milestone_ids ?? [],
            excluded_events: chosen.excluded_milestone_ids ?? [],
          }
        : null;

      const res = await api.generateGenesis(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        opening_conditions: opening as unknown as Record<string, unknown>,
        selected_anchor: selectedAnchor,
      });
      setGenesis(res.document);
      setGenesisProblems(Array.isArray(res.problems) ? res.problems : []);
      await persist({ genesis: res.document }, 4);
    });

  const confirmGenesis = () =>
    run("confirm-genesis", async () => {
      if (!genesis) throw new Error("还没有初始状态可以确认。");
      const id = await ensureDraft();
      const res = await api.confirmArchitectureGenesis(
        id,
        genesis as unknown as Record<string, unknown>,
        (opening ?? null) as unknown as Record<string, unknown> | null,
      );
      const doc = res.genesis;
      if (isGenesisDocument(doc)) {
        setGenesis(doc);
        await persist({ genesis: doc }, 4);
      }
      setGateDone((prev) => ({ ...prev, 4: true }));
      setGate(5);
    });

  // -----------------------------------------------------------------------
  // Gate 5：创作契约
  // -----------------------------------------------------------------------
  const generateArchitecture = () => {
    if (busyRef.current) return;
    run("architecture", async () => {
      if (!kernel || !bible || !genesis) throw new Error("先确认内核、圣经与初始状态。");
      const id = await ensureDraft();
      const res = await api.generateArchitecture(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        contract: (baselineContract ?? null) as unknown as Record<string, unknown> | null,
        opening_conditions: (opening ?? {}) as unknown as Record<string, unknown>,
        genesis: genesis as unknown as Record<string, unknown>,
      });
      setArchitecture(res.document);
      setArchitectureProblems(Array.isArray(res.problems) ? res.problems : []);
      await persist({ architecture: res.document }, 6);
    });
  };

  const confirmArchitecture = () =>
    run("confirm-architecture", async () => {
      if (!architecture) throw new Error("还没有叙事架构可以确认。");
      const id = await ensureDraft();
      const res = await api.confirmArchitecture(id, {
        document: architecture,
        bible: (bible ?? null) as unknown as Record<string, unknown> | null,
        contract: (baselineContract ?? null) as unknown as Record<string, unknown> | null,
        opening_conditions: (opening ?? null) as unknown as Record<string, unknown> | null,
      });
      if (isArchitectureDocument(res.document)) {
        setArchitecture(res.document);
      } else if (res.document && typeof res.document === "object") {
        setArchitecture(res.document as unknown as ArchitectureDocument);
      }
      setArchitectureProblems(Array.isArray(res.problems) ? res.problems : []);
      await persist({ architecture: res.document ?? architecture }, 6);
    });

  const generatePlan = () =>
    run("plan", async () => {
      if (!bible) throw new Error("先确认圣经。");
      if (!architecture || architecture.design_status !== "confirmed") {
        throw new Error("叙事架构还没确认：细纲只能落在已确认的结构里。");
      }
      const id = await ensureDraft();
      const res = await api.generateStoryPlan({
        title: (kernel?.story_premise ?? "").slice(0, 60),
        genre_primary: genrePrimary,
        platform_id: platformId,
        world_bible: (syncedBible || bible) as typeof bible,
        characters: ((syncedBible?.characters as typeof bible.characters) || bible.characters),
        length_preset: lengthPreset,
        project_id: id,
        opening_conditions: (opening ?? {}) as unknown as Record<string, unknown>,
        genesis: (genesis ?? {}) as unknown as Record<string, unknown>,
        architecture: architecture as unknown as Record<string, unknown>,
        contract: (baselineContract ?? {}) as unknown as Record<string, unknown>,
      });
      setPlan(res);
      await persist({ plan: res, length_preset: lengthPreset }, 6);
      void performBibleSync(architecture, res);
    });

  const compileBaselineContract = () =>
    run("compile-contract", async () => {
      if (!kernel || !bible || !genesis) throw new Error("先确认内核、圣经与初始状态。");
      const id = await ensureDraft();
      const res = await api.compileContractBaselineV2(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        genesis: genesis as unknown as Record<string, unknown>,
        opening: opening as unknown as Record<string, unknown>,
      });
      setBaselineContract(res.contract);
      setContractProblems(res.problems ?? []);
      await persist({ contract: res.contract }, 5);
    });

  const confirmBaselineContract = () =>
    run("confirm-contract", async () => {
      if (!baselineContract) throw new Error("请先编译基础创作契约。");
      const id = await ensureDraft();
      await api.confirmContractStep(id, baselineContract as unknown as Record<string, unknown>);
      setGateDone((prev) => ({ ...prev, 5: true }));
      await persist({ contract: baselineContract, contract_confirmed: true }, 5);
      setGate(6);
    });

  const performBibleSync = async (arch: ArchitectureDocument, currentPlan: OnboardingPlanResult) => {
    try {
      const id = await ensureDraft();
      const syncRes = await api.syncBible(id, {
        architecture: arch as unknown as Record<string, unknown>,
        plan: currentPlan as unknown as Record<string, unknown>,
        bible: (syncedBible || bible) as unknown as Record<string, unknown>,
      });
      setBiblePatch(syncRes.patch);
      setSyncedBible(syncRes.updated_bible);

      // 升级为结构性契约
      const baseToUpgrade = baselineContract;
      if (baseToUpgrade) {
        const upgradeRes = await api.upgradeStructuralContractV2(id, {
          baseline_contract: baseToUpgrade as unknown as Record<string, unknown>,
          architecture: arch as unknown as Record<string, unknown>,
          plan: currentPlan as unknown as Record<string, unknown>,
          bible: syncRes.updated_bible,
          new_character_guards: syncRes.new_character_guards,
        });
        setStructuralContract(upgradeRes.contract);
        await persist(
          {
            contract: upgradeRes.contract,
            synced_bible: syncRes.updated_bible,
            bible_patch: syncRes.patch,
          },
          5,
        );
      }
    } catch (e) {
      console.warn("Bible sync or structural contract upgrade failed:", e);
    }
  };

  const finalize = () =>
    run("finalize", async () => {
      if (!plan) throw new Error("还没有规划：开书事务需要前三章的细纲。");
      if (!genesis) throw new Error("还没有初始状态。");
      if (!architecture) throw new Error("还没有叙事架构。");
      const id = await ensureDraft();

      // 初始化 Runtime State v2.0
      try {
        await api.initRuntimeStateV2(id, {
          genesis: genesis as unknown as Record<string, unknown>,
          bible: (syncedBible || bible) as unknown as Record<string, unknown>,
          contract: (structuralContract || baselineContract) as unknown as Record<string, unknown>,
          architecture: architecture as unknown as Record<string, unknown>,
          plan: plan as unknown as Record<string, unknown>,
        });
      } catch (e) {
        console.warn("Init runtime state v2 failed:", e);
      }

      const res = await api.finalizeArchitectureOnboarding(id, {
        title: String(kernel?.story_identity?.title ?? ""),
        seed_idea: ideaText,
        // 空串不是合法的 `genres.code`：不选就交给服务端按内核/草稿推断。
        genre_primary: genrePrimary || undefined,
        platform_id: platformId,
        length_preset: lengthPreset,
        pov_mode: povMode,
        story_scale: storyScale,
        chapter_word_target: chapterWordTarget,
        word_count_target: wordCountTarget,
        opening_style: openingStyle,
        plan,
        kernel,
        opening_conditions: opening,
        genesis,
        architecture,
        contract: (structuralContract || baselineContract) as unknown as ContractDocument,
      });
      localStorage.removeItem("noveldirector.active-draft");
      draftIdRef.current = null;
      onCreated(res.project_id, res.first_chapter_id);
      onClose();
    });

  // -----------------------------------------------------------------------
  // 左栏与底部动作：沿用旧页的行进方式（回看不重跑，下一步才生成/确认）
  // -----------------------------------------------------------------------
  const canVisit = (target: Gate): boolean => {
    if (target === 1) return true;
    if (target === 2) return gateDone[1] || Boolean(ideaText.trim()) || Boolean(kernel);
    if (target === 3) return gateDone[2] || Boolean(bible);
    if (target === 4) return gateDone[3] || Boolean(opening) || Boolean(genesis);
    if (target === 5) return gateDone[4] || Boolean(structuralContract) || Boolean(baselineContract);
    if (target === 6) return gateDone[5] || Boolean(architecture) || Boolean(plan);
    return false;
  };

  const visitStep = (target: Gate) => {
    if (busyRef.current || !canVisit(target)) return;
    setGate(target);
  };

  const currentStep = STEPS.find((s) => s.num === gate) ?? STEPS[0];
  const saving = busy !== null;
  const saveLabel =
    saveState === "saving"
      ? "保存中…"
      : saveState === "error"
        ? "未保存，稍后重试"
        : savedAt
          ? `已保存 · ${new Date(savedAt).toLocaleTimeString("zh-CN", {
              hour: "2-digit",
              minute: "2-digit",
            })}`
          : draftId
            ? "已保存"
            : "改动会自动保存";

  // 底部主按钮：每一步的「下一步」到底是生成、确认还是换页，由流程决定。
  const footer: {
    label: string;
    onClick: () => void;
    disabled: boolean;
    title?: string;
  } = (() => {
    if (gate === 1) {
      if (!kernel) {
        return {
          label: busy === "kernel" ? "正在提炼故事内核..." : "下一步：生成故事内核 →",
          onClick: generateKernel,
          disabled: saving || !ideaText.trim(),
          title: ideaText.trim() ? "" : "先写下故事创意",
        };
      }
      return {
        label: "下一步：查看/编辑故事内核 →",
        onClick: () => setGate(2),
        disabled: false,
      };
    }

    if (gate === 2) {
      if (!kernel) {
        return {
          label: busy === "kernel" ? "正在提炼故事内核..." : "生成故事内核 →",
          onClick: generateKernel,
          disabled: saving || !ideaText.trim(),
          title: ideaText.trim() ? "" : "先在小说设定中写下故事创意",
        };
      }
      if (!gateDone[2]) {
        return {
          label: busy === "confirm-kernel" ? "正在确认内核..." : "确认内核，进入下一步 →",
          onClick: confirmKernel,
          disabled: saving,
        };
      }
      return {
        label: "下一步：世界圣经 →",
        onClick: () => setGate(3),
        disabled: false,
      };
    }

    if (gate === 3) {
      if (!bible) {
        return {
          label: busy === "bible" ? "正在按内核生成设定集与角色..." : "下一步：按内核展开世界圣经 →",
          onClick: generateBible,
          disabled: saving,
        };
      }
      if (!gateDone[3]) {
        return {
          label: busy === "confirm-bible" ? "正在确认圣经..." : "确认圣经，进入下一步 →",
          onClick: confirmBible,
          disabled: saving,
        };
      }
      return {
        label: "下一步：初始状态 →",
        onClick: () => setGate(4),
        disabled: false,
      };
    }

    if (gate === 4) {
      if (!opening) {
        return {
          label: busy === "opening" ? "正在推导开局条件..." : "下一步：确定开局条件 →",
          onClick: () => proposeOpening(),
          disabled: saving,
        };
      }
      if (!anchorConfirmed(opening)) {
        return {
          label: "确认时间点：就按这一刻开局 →",
          onClick: confirmAnchor,
          disabled: saving,
        };
      }
      if (!genesis) {
        return {
          label: busy === "genesis" ? "正在推导初始状态..." : "下一步：生成初始状态 →",
          onClick: generateGenesis,
          disabled: saving,
        };
      }
      if (!gateDone[4]) {
        return {
          label: busy === "confirm-genesis" ? "正在校验并确认..." : "确认初始状态，进入下一步 →",
          onClick: confirmGenesis,
          disabled: saving,
        };
      }
      return {
        label: "下一步：创作契约 →",
        onClick: () => setGate(5),
        disabled: false,
      };
    }

    if (gate === 5) {
      if (!baselineContract) {
        return {
          label: busy === "compile-contract" ? "正在编译创作契约..." : "下一步：编译创作契约 →",
          onClick: compileBaselineContract,
          disabled: saving,
        };
      }
      if (!gateDone[5]) {
        return {
          label: busy === "confirm-contract" ? "正在确认契约..." : "确认创作契约，进入规划 →",
          onClick: confirmBaselineContract,
          disabled: saving,
        };
      }
      return {
        label: "下一步：规划与建书 →",
        onClick: () => setGate(6),
        disabled: false,
      };
    }

    if (!architecture) {
      return {
        label: busy === "architecture" ? "正在设计叙事架构..." : "下一步：生成叙事架构 →",
        onClick: generateArchitecture,
        disabled: saving,
      };
    }
    if (architecture.design_status !== "confirmed") {
      return {
        label: busy === "confirm-architecture" ? "正在确认架构..." : "确认叙事架构 →",
        onClick: confirmArchitecture,
        disabled: saving,
      };
    }
    if (!plan) {
      return {
        label: busy === "plan" ? "正在规划黄金三章..." : "下一步：生成前三章细纲 →",
        onClick: generatePlan,
        disabled: saving,
      };
    }
    return {
      label: busy === "finalize" ? "正在同步设定并建书..." : "确认并建书 →",
      onClick: finalize,
      disabled: saving || !genesis || !architecture,
    };
  })();

  return (
    <div className="onboarding-page">
      <header className="onboarding-head">
        <button className="ghost" onClick={() => void handleExit()}>
          ← 书架
        </button>
        <div className="onboarding-head-title">
          <h2>新的立项</h2>
          <Badge tone="accent">
            {gateDone[5] ? "立项中 · 待建书" : `立项中 · 第 ${gate} 步`}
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
            const isDone = Boolean(gateDone[s.num]);
            const isReachable = canVisit(s.num);
            const isCurrent = gate === s.num;
            const isInProgress = isReachable && !isDone;

            const classNames = [
              "onboarding-step",
              isCurrent ? "is-current" : "",
              isDone ? "is-done" : "",
              isInProgress ? "is-in-progress" : "",
              !isReachable ? "is-unstarted" : "",
            ]
              .filter(Boolean)
              .join(" ");

            return (
              <button
                key={s.num}
                className={classNames}
                onClick={() => visitStep(s.num)}
                disabled={!isReachable}
                title={
                  isDone
                    ? "已完成（点击回看，不会重新生成）"
                    : isInProgress
                      ? "进行中（点击进入此步骤）"
                      : "未开始（请先完成前面的步骤）"
                }
              >
                <span className="onboarding-step-num">{isDone ? "✓" : s.num}</span>
                <span className="onboarding-step-text">
                  <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <b>{s.title}</b>
                    {isInProgress && (
                      <span className="onboarding-badge-progress">进行中</span>
                    )}
                  </span>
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

            {loading && <Spinner label="读取立项进度…" />}

            {/* 第 1 步：创意 → 内核 */}
            {!loading && gate === 1 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div>
                  <label
                    style={{
                      display: "block",
                      marginBottom: "6px",
                      fontWeight: 600,
                      color: "#f0f6fc",
                    }}
                  >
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
                    placeholder="描述您的核心主角、生存困境、主要冲突或核心悬念..."
                  />
                </div>

                <div>
                  <label style={{ display: "block", marginBottom: "6px", color: "#8b949e" }}>
                    创作约束（可选）：
                  </label>
                  <textarea
                    value={constraints}
                    onChange={(e) => setConstraints(e.target.value)}
                    rows={2}
                    style={{
                      width: "100%",
                      boxSizing: "border-box",
                      backgroundColor: "#0d1117",
                      border: "1px solid #30363d",
                      borderRadius: "6px",
                      padding: "8px 10px",
                      color: "#f0f6fc",
                      fontSize: "13px",
                      lineHeight: 1.5,
                    }}
                    placeholder="例如：好友最终必须死，不许复活；过程要幽默，不能写成苦大仇深。"
                  />
                  <div style={{ fontSize: "11px", color: "#6e7681", marginTop: "4px" }}>
                    写在这里的内容会被当作硬约束，AI 推断不得覆盖；留空表示未提供。
                  </div>
                </div>

                <div style={{ display: "flex", gap: "16px" }}>
                  <div style={{ flex: 1 }}>
                    <label style={{ display: "block", marginBottom: "6px", color: "#8b949e" }}>
                      首发投放平台：
                    </label>
                    <select
                      value={platformId}
                      onChange={(e) => handlePlatformChange(e.target.value)}
                      style={{
                        width: "100%",
                        backgroundColor: "#0d1117",
                        border: "1px solid #30363d",
                        borderRadius: "6px",
                        padding: "8px 10px",
                        color: "#f0f6fc",
                      }}
                    >
                      <option value="fanqie">
                        番茄小说（快节奏、前三章极速打脸爽感、高情绪反馈）
                      </option>
                      <option value="qidian">
                        起点中文网（深设定、慢热铺陈、世界观沉浸感）
                      </option>
                      <option value="faloo">
                        飞卢小说（极快节奏、开局爆点、高密度正反馈）
                      </option>
                      <option value="jjwxc">
                        晋江文学城（重心理与细腻情感拉扯、氛围感强）
                      </option>
                      <option value="zhihu">
                        知乎故事/盐选（第一人称真实感、高反转、短篇脑洞）
                      </option>
                    </select>
                  </div>
                  <div style={{ flex: 1 }}>
                    <label style={{ display: "block", marginBottom: "6px", color: "#8b949e" }}>
                      核心题材（可选）：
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
                      <option value="">由系统根据创意判断</option>
                      <option value="scifi">科幻 / 赛博朋克</option>
                      <option value="apocalypse">末世危机 / 安全屋囤货</option>
                      <option value="xianxia">传统仙侠 / 凡人流</option>
                      <option value="suspense">悬疑克苏鲁 / 调查员</option>
                      <option value="time_loop">时间循环 / 智斗生死游戏</option>
                      <option value="light_comedy">轻喜剧 / 反套路爽文</option>
                    </select>
                  </div>
                </div>

                {/* 创作控制配置（人称视角、体量、字数预算、开局偏好） */}
                <div
                  style={{
                    backgroundColor: "#161b22",
                    border: "1px solid #30363d",
                    borderRadius: "8px",
                    padding: "14px 16px",
                    marginTop: "14px",
                  }}
                >
                  <div
                    style={{
                      fontSize: "13px",
                      fontWeight: 600,
                      color: "#58a6ff",
                      marginBottom: "12px",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                    }}
                  >
                    <span>⚙️ 创作控制配置（已根据所选平台智能预设，可自由微调）</span>
                    <span style={{ fontSize: "11px", color: "#8b949e", fontWeight: "normal" }}>
                      精准控制叙事视角、全书体量与开篇节奏
                    </span>
                  </div>

                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "14px" }}>
                    {/* 人称视角 */}
                    <div>
                      <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "#8b949e" }}>
                        人称视角（POV）：
                      </label>
                      <select
                        value={povMode}
                        onChange={(e) => setPovMode(e.target.value as POVMode)}
                        style={{
                          width: "100%",
                          backgroundColor: "#0d1117",
                          border: "1px solid #30363d",
                          borderRadius: "6px",
                          padding: "7px 10px",
                          color: "#f0f6fc",
                          fontSize: "13px",
                        }}
                      >
                        <option value="third_limited">第三人称有限视角（默认推荐：跟紧主角感官，防出戏）</option>
                        <option value="first_person">第一人称视角（强代入、高频内心独白、知乎脑洞）</option>
                        <option value="third_multiple">第三人称多视角（群像交织、多线并行推进）</option>
                        <option value="third_omniscient">第三人称全知视角（全局上帝视角、史诗大格局）</option>
                      </select>
                    </div>

                    {/* 开局切入偏好 */}
                    <div>
                      <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "#8b949e" }}>
                        开局切入偏好：
                      </label>
                      <select
                        value={openingStyle}
                        onChange={(e) => setOpeningStyle(e.target.value as OpeningStyle)}
                        style={{
                          width: "100%",
                          backgroundColor: "#0d1117",
                          border: "1px solid #30363d",
                          borderRadius: "6px",
                          padding: "7px 10px",
                          color: "#f0f6fc",
                          fontSize: "13px",
                        }}
                      >
                        <option value="auto">AI 智能推荐（根据题材与爽点自主推荐最佳锚点）</option>
                        <option value="chronological_from_zero">顺叙·从零展开（从日常/前置状态稳步展开）</option>
                        <option value="crisis_in_medias_res">突发危机·半路杀入（开局即直面高压冲突生死破局）</option>
                        <option value="flashback_suspense">倒叙悬念·预告逆转（结果先行，高悬念钩子）</option>
                      </select>
                    </div>

                    {/* 全书体量档位 */}
                    <div>
                      <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "#8b949e" }}>
                        全书体量规划：
                      </label>
                      <select
                        value={storyScale}
                        onChange={(e) => {
                          const scale = e.target.value as StoryScale;
                          setStoryScale(scale);
                          if (scale === "short_1_5w" || scale === "short") setWordCountTarget(30000);
                          else if (scale === "novella_5_15w") setWordCountTarget(100000);
                          else if (scale === "medium_15_50w" || scale === "medium") setWordCountTarget(300000);
                          else if (scale === "long_50w_plus" || scale === "long") setWordCountTarget(800000);
                        }}
                        style={{
                          width: "100%",
                          backgroundColor: "#0d1117",
                          border: "1px solid #30363d",
                          borderRadius: "6px",
                          padding: "7px 10px",
                          color: "#f0f6fc",
                          fontSize: "13px",
                        }}
                      >
                        <option value="short_1_5w">短篇（1万 ~ 5万中文字符 / 适合知乎、反转脑洞）</option>
                        <option value="novella_5_15w">中短篇（5万 ~ 15万中文字符 / 适合轻小说、快节奏单卷）</option>
                        <option value="medium_15_50w">中长篇（15万 ~ 50万中文字符 / 适合晋江、精品单部）</option>
                        <option value="long_50w_plus">长篇连载（50万中文字符以上 / 适合起点、番茄商业长篇）</option>
                      </select>
                    </div>

                    {/* 目标字数与单章建议字数 */}
                    <div style={{ display: "flex", gap: "10px" }}>
                      <div style={{ flex: 1 }}>
                        <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "#8b949e" }}>
                          预计总字数（万字）：
                        </label>
                        <input
                          type="number"
                          step="1"
                          min="1"
                          max="1000"
                          value={Math.round(wordCountTarget / 10000)}
                          onChange={(e) => {
                            const val = parseFloat(e.target.value);
                            if (!isNaN(val) && val > 0) {
                              setWordCountTarget(Math.round(val * 10000));
                            }
                          }}
                          style={{
                            width: "100%",
                            backgroundColor: "#0d1117",
                            border: "1px solid #30363d",
                            borderRadius: "6px",
                            padding: "7px 10px",
                            color: "#f0f6fc",
                            fontSize: "13px",
                          }}
                        />
                      </div>
                      <div style={{ flex: 1 }}>
                        <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "#8b949e" }}>
                          单章建议字数（字）：
                        </label>
                        <input
                          type="number"
                          step="100"
                          min="500"
                          max="10000"
                          value={chapterWordTarget}
                          onChange={(e) => {
                            const val = parseInt(e.target.value, 10);
                            if (!isNaN(val) && val >= 500) {
                              setChapterWordTarget(val);
                            }
                          }}
                          style={{
                            width: "100%",
                            backgroundColor: "#0d1117",
                            border: "1px solid #30363d",
                            borderRadius: "6px",
                            padding: "7px 10px",
                            color: "#f0f6fc",
                            fontSize: "13px",
                          }}
                        />
                      </div>
                    </div>
                  </div>
                </div>

                {kernel && (
                  <div
                    style={{
                      marginTop: 16,
                      padding: "12px 16px",
                      backgroundColor: "#161b22",
                      border: "1px solid #30363d",
                      borderRadius: 6,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                    }}
                  >
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600, color: "#7ee787" }}>
                        ✓ 故事内核已生成（版本 v{kernelPointer?.working_version || 1}）
                      </div>
                      <div style={{ fontSize: 12, color: "#8b949e", marginTop: 2 }}>
                        小说设定已就绪。点击下方主按钮或右侧进入【第 2 步：故事内核】查看并微调 AI 推演出的内核全要素。
                      </div>
                    </div>
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => setGate(2)}
                      style={{ fontSize: 12, color: "#58a6ff", border: "1px solid #58a6ff44" }}
                    >
                      查看故事内核 →
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* 第 2 步：故事内核 (Story Kernel) */}
            {!loading && gate === 2 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div
                  style={{
                    backgroundColor: "#1c2128",
                    border: "1px solid #30363d",
                    borderRadius: 8,
                    padding: "12px 16px",
                  }}
                >
                  <div
                    style={{
                      fontSize: 14,
                      fontWeight: 600,
                      color: "#a371f7",
                      marginBottom: 4,
                    }}
                  >
                    🧬 故事内核 —— 这本书是谁
                  </div>
                  <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6 }}>
                    内核只回答「这是什么故事」，不写设定。世界观是下一步按它长出来的，
                    契约是后续推出的尺子——两样都不能反过来改身份。
                  </div>
                </div>

                {!kernel && (
                  <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                    <Empty>还没有故事内核。请点击下方按钮由 AI 基于第 1 步的小说设定推炼故事内核。</Empty>
                    <button
                      className="primary"
                      onClick={generateKernel}
                      disabled={saving || !ideaText.trim()}
                      style={{ padding: "8px 20px", fontSize: 14 }}
                    >
                      {busy === "kernel" ? "正在提炼故事内核..." : "🧬 生成故事内核"}
                    </button>
                  </div>
                )}

                {kernel && (
                  <div>
                    {kernelProblems.length > 0 && (
                      <div
                        style={{
                          backgroundColor: "#da363322",
                          border: "1px solid #f85149",
                          borderRadius: 6,
                          padding: "8px 12px",
                          marginBottom: 14,
                          fontSize: 12,
                          color: "#ff7b72",
                        }}
                      >
                        {kernelProblems.join("；")}
                      </div>
                    )}

                    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                      <DocumentVersionHeader
                        docType="kernel"
                        docTitle="🧬 故事内核 (Story Kernel)"
                        docSubtitle="确定故事核心骨干与创作者硬约束"
                        pointer={kernelPointer}
                        envelope={kernelEnvelope}
                        auditReport={kernelAudit}
                        isAuditing={isAuditingKernel}
                        isRegenerating={busy === "kernel"}
                        onRunAudit={handleAuditKernel}
                        onDiscardDraft={handleDiscardKernelDraft}
                        onRegenerate={() => {
                          if (window.confirm("确定要重新生成故事内核吗？这将由 AI 重新推炼并覆盖当前的所有内核数据。")) {
                            generateKernel();
                          }
                        }}
                      />
                      <KernelEditor
                        kernel={kernel}
                        onChange={setKernel}
                        projectId={draftId || undefined}
                        fieldSources={kernelEnvelope?.field_sources}
                        workingVersion={kernelPointer?.working_version || 1}
                        onRefreshEnvelope={refreshKernelEnvelope}
                      />
                      <div
                        style={{
                          display: "flex",
                          gap: 12,
                          alignItems: "center",
                          flexWrap: "wrap",
                          padding: "10px 14px",
                          backgroundColor: "#161b22",
                          border: "1px solid #30363d",
                          borderRadius: 6,
                          marginTop: 4,
                        }}
                      >
                        <button
                          type="button"
                          className="ghost"
                          disabled={saving || busy === "kernel"}
                          onClick={() => {
                            if (window.confirm("确定要重新生成故事内核吗？这将由 AI 重新推炼并覆盖当前的所有内核数据。")) {
                              generateKernel();
                            }
                          }}
                          style={{
                            fontSize: 12,
                            color: "#d2a8ff",
                            border: "1px solid #8957e544",
                            borderRadius: 4,
                            padding: "5px 12px",
                            cursor: busy === "kernel" ? "not-allowed" : "pointer",
                            fontWeight: 500,
                          }}
                        >
                          {busy === "kernel" ? "正在重新生成内核..." : "🔄 重新生成内核"}
                        </button>
                        <span style={{ fontSize: 11, color: "#8b949e", lineHeight: 1.6 }}>
                          如需重构故事主线、核心矛盾或主角目标，点击将基于第 1 步原始创意与偏好重新推炼全部内核数据并覆盖当前草稿。
                        </span>
                      </div>
                    </div>

                    {gateDone[2] && (
                      <div style={{ fontSize: 11, color: "#3fb950", marginTop: 10 }}>
                        ✓ 内核已确认，后续步骤只读它；要改身份请开修订版本。
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* 第 3 步：世界圣经 + Baseline 契约预览 */}
            {!loading && gate === 3 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div
                  style={{
                    backgroundColor: "#1c2128",
                    border: "1px solid #30363d",
                    borderRadius: 8,
                    padding: "12px 16px",
                  }}
                >
                  <div
                    style={{
                      fontSize: 14,
                      fontWeight: 600,
                      color: "#3fb950",
                      marginBottom: 4,
                    }}
                  >
                    🌍 世界圣经 —— 身份长出来的设定
                  </div>
                  <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6 }}>
                    每次写入都是新版本；只有确认才推进 bible_version。确认时会顺带编译
                    Baseline 契约（身份 / 世界 / 规则），结构性条款要等第四步规划完成。
                  </div>
                </div>

                {!bible && <Empty>还没有圣经草案。</Empty>}

                {bible && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                    <DocumentVersionHeader
                      docType="bible"
                      docTitle="🌍 世界圣经 (World Bible)"
                      docSubtitle="基于已确认内核展开的世界设定、势力、道具与人物关系网络"
                      pointer={biblePointer}
                      envelope={bibleEnvelope}
                      auditReport={bibleAudit}
                      isAuditing={isAuditingBible}
                      isRegenerating={busy === "bible"}
                      onRunAudit={handleAuditBible}
                      onDiscardDraft={handleDiscardBibleDraft}
                      onRegenerate={generateBible}
                    />
                    <BibleCard
                      bible={bible}
                      projectId={draftId || undefined}
                      fieldSources={bibleEnvelope?.field_sources}
                      workingVersion={biblePointer?.working_version || 1}
                      isConfirmedDoc={bibleEnvelope?.lifecycle_status === "confirmed"}
                      onRefreshEnvelope={refreshBibleEnvelope}
                    />
                  </div>
                )}

                {bible && !gateDone[3] && (
                  <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                    <button
                      className="ghost"
                      onClick={generateBible}
                      disabled={saving}
                      style={{ padding: "4px 12px", fontSize: 12 }}
                    >
                      {busy === "bible" ? "重新生成中..." : "重新生成草案（会丢掉当前这份）"}
                    </button>
                    <span style={{ fontSize: 11, color: "#6e7681", lineHeight: 1.7 }}>
                      确认后还会再生成一版新文档；草案可以反复重来，确认版本才是下游的引用对象。
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* 第 4 步：开局切入点（Step 3A） + 初始世界基线（Step 3B） */}
            {!loading && gate === 4 && (
              <div style={{ display: "grid", gap: 20 }}>
                {/* Step 3A：开局锚点提案 */}
                <div
                  style={{
                    backgroundColor: "#1c2128",
                    border: "1px solid #30363d",
                    borderRadius: 8,
                    padding: "14px 18px",
                  }}
                >
                  <div
                    style={{
                      fontSize: 15,
                      fontWeight: 700,
                      color: "#58a6ff",
                      marginBottom: 4,
                    }}
                  >
                    ⏱️ Step 3A：开局锚点提案（轻量因果时间轴切分）
                  </div>
                  <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6 }}>
                    先排因果时间轴，再给出 2~4 个叙事节奏不同的开局切入点供作者拍板。
                  </div>
                </div>

                {!opening && (
                  <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                    <Empty>还没有开局锚点提案。</Empty>
                    <button
                      className="primary"
                      onClick={() => proposeOpening()}
                      disabled={saving}
                      style={{ padding: "8px 20px", fontSize: 14 }}
                    >
                      {busy === "opening" ? "正在推导时间轴与候选切入点..." : "🚀 生成开局锚点提案（Step 3A）"}
                    </button>
                  </div>
                )}

                {opening && (
                  <OpeningConditionsCard
                    document={opening}
                    problems={openingProblems}
                    onConfirm={gateDone[4] ? undefined : confirmAnchor}
                    onUnlock={gateDone[4] ? undefined : unlockAnchor}
                    busy={busy === "opening"}
                  />
                )}

                {opening && !gateDone[4] && (
                  <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                    <button
                      className="ghost"
                      onClick={() => proposeOpening()}
                      disabled={saving}
                      style={{ padding: "4px 12px", fontSize: 12 }}
                    >
                      {busy === "opening" ? "重新推导中..." : "重新生成开局锚点提案"}
                    </button>
                  </div>
                )}

                {/* Step 3B：初始世界基线 Genesis v2.0 */}
                <div
                  style={{
                    backgroundColor: "#1c2128",
                    border: "1px solid #30363d",
                    borderRadius: 8,
                    padding: "14px 18px",
                    marginTop: 8,
                  }}
                >
                  <div
                    style={{
                      fontSize: 15,
                      fontWeight: 700,
                      color: "#3fb950",
                      marginBottom: 4,
                    }}
                  >
                    🌍 Step 3B：初始世界基线 Genesis v2.0（唯一真相源）
                  </div>
                  <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6 }}>
                    根据锁定的开局时刻实例化 t=0 客观世界状态。由后端确定性计算状态清单，杜绝未来事件泄漏。
                  </div>
                </div>

                {!genesis && (
                  <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                    <Empty>
                      {opening && anchorConfirmed(opening)
                        ? "切入时刻已锁定，请点击下方按钮生成 Genesis 初始世界基线。"
                        : "请先在上方 Step 3A 选定并锁定开局切入点。"}
                    </Empty>
                    {opening && anchorConfirmed(opening) && (
                      <button
                        className="primary"
                        onClick={generateGenesis}
                        disabled={saving}
                        style={{ padding: "8px 24px", fontSize: 14 }}
                      >
                        {busy === "genesis" ? "正在实例化初始世界基线..." : "⚡ 实例化初始世界基线 Genesis v2.0"}
                      </button>
                    )}
                  </div>
                )}

                {genesis && (
                  <GenesisCard
                    document={genesis}
                    problems={genesisProblems}
                    characters={bible?.characters || []}
                    onConfirm={gateDone[4] ? undefined : confirmGenesis}
                    busy={busy === "confirm-genesis"}
                  />
                )}

                {genesis && !gateDone[4] && (
                  <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                    <button
                      className="ghost"
                      onClick={generateGenesis}
                      disabled={saving || !opening || !anchorConfirmed(opening)}
                      title={opening && anchorConfirmed(opening) ? "" : "先确认开局时间点"}
                      style={{ padding: "4px 12px", fontSize: 12 }}
                    >
                      {busy === "genesis" ? "重新推导中..." : "重新生成草案"}
                    </button>
                    <span style={{ fontSize: 11, color: "#6e7681", lineHeight: 1.7 }}>
                      Genesis 确认后即冻结；之后所有状态都是「它 + 已提交的 Delta」。
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* 第 5 步：创作契约 (Baseline Contract) */}
            {!loading && gate === 5 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div
                  style={{
                    backgroundColor: "#1c2128",
                    border: "1px solid #30363d",
                    borderRadius: 8,
                    padding: "12px 16px",
                  }}
                >
                  <div
                    style={{
                      fontSize: 14,
                      fontWeight: 600,
                      color: "#58a6ff",
                      marginBottom: 4,
                    }}
                  >
                    ⚖️ 基础创作契约（Baseline Contract）
                  </div>
                  <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6 }}>
                    确定性代码自动编译 Genesis 与 Bible 中的时间线禁区、剧透锁与规则天花板；LLM 提炼角色防 OOC 语言指纹与全书文风护栏。作为后续叙事架构与细纲规划的硬边界。
                  </div>
                </div>

                {!baselineContract && (
                  <div
                    style={{
                      border: "1px dashed #30363d",
                      borderRadius: 8,
                      padding: "24px 16px",
                      textAlign: "center",
                    }}
                  >
                    <div style={{ fontSize: 13, color: "#c9d1d9", marginBottom: 6 }}>
                      尚未编译基础创作契约
                    </div>
                    <div style={{ fontSize: 12, color: "#8b949e", marginBottom: 12 }}>
                      代码将确定性抽取 Genesis 未发生里程碑、Bible 谜题与能力上限，并生成人物防 OOC 规则。
                    </div>
                    <button
                      className="primary"
                      onClick={compileBaselineContract}
                      disabled={saving}
                      style={{ padding: "6px 16px" }}
                    >
                      {busy === "compile-contract" ? "正在编译契约..." : "编译基础创作契约"}
                    </button>
                  </div>
                )}

                {baselineContract && (
                  <ContractCard
                    document={baselineContract}
                    problems={contractProblems}
                    milestones={opening?.story_milestones}
                    onConfirm={gateDone[5] ? undefined : confirmBaselineContract}
                    busy={busy === "confirm-contract"}
                  />
                )}

                {baselineContract && (
                  <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                    <button
                      className="ghost"
                      onClick={compileBaselineContract}
                      disabled={saving}
                      style={{ padding: "4px 12px", fontSize: 12 }}
                    >
                      {busy === "compile-contract" ? "重新编译中..." : "重新编译契约"}
                    </button>
                    <span style={{ fontSize: 11, color: "#6e7681", lineHeight: 1.7 }}>
                      确认后进入第 6 步（叙事架构与细纲规划）。后续规划中若引入新实体，将触发增量 Bible 同步与契约升级。
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* 第 6 步：规划与建书 */}
            {!loading && gate === 6 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div
                  style={{
                    backgroundColor: "#1c2128",
                    border: "1px solid #30363d",
                    borderRadius: 8,
                    padding: "12px 16px",
                  }}
                >
                  <div
                    style={{
                      fontSize: 14,
                      fontWeight: 600,
                      color: "#a371f7",
                      marginBottom: 4,
                    }}
                  >
                    🧭 全书战略架构与章节路标规划（Blueprint v3.0）
                  </div>
                  <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6 }}>
                    依循已确认的内核、圣经、初始状态与创作契约，推演全书战略蓝图与开篇章节必达路标。规划完成后将自动受控同步世界设定，并直接建书进入导演台。
                  </div>
                </div>

                {!architecture && <Empty>还没有叙事架构草案。</Empty>}

                {architecture && (
                  <ArchitectureCard
                    document={architecture}
                    problems={architectureProblems}
                    characters={bible?.characters || []}
                    onConfirm={
                      architecture.design_status === "confirmed"
                        ? undefined
                        : confirmArchitecture
                    }
                    busy={busy === "confirm-architecture"}
                  />
                )}

                {architecture && architecture.design_status !== "confirmed" && (
                  <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                    <button
                      className="ghost"
                      onClick={generateArchitecture}
                      disabled={saving}
                      style={{ padding: "4px 12px", fontSize: 12 }}
                    >
                      {busy === "architecture"
                        ? "重新生成中..."
                        : "重新生成草案（会丢掉当前这份）"}
                    </button>
                    <span style={{ fontSize: 11, color: "#6e7681", lineHeight: 1.7 }}>
                      确认后才能生成前三章章节路标：路标不能另起主线，也不能替你决定结局。
                    </span>
                  </div>
                )}


                {plan && (
                  <div>
                    <div
                      style={{
                        backgroundColor: "#1c2128",
                        padding: "12px 16px",
                        borderRadius: "8px",
                        border: "1px solid #30363d",
                        marginBottom: "16px",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        flexWrap: "wrap",
                        gap: 12,
                      }}
                    >
                      <div>
                        <div
                          style={{
                            fontSize: "14px",
                            fontWeight: 600,
                            color: "#58a6ff",
                            marginBottom: "4px",
                          }}
                        >
                          📖 {plan.volume_title}
                        </div>
                        <div style={{ fontSize: "12px", color: "#8b949e" }}>
                          <strong>本卷核心主线矛盾：</strong>
                          {plan.volume_goal}
                        </div>
                      </div>
                      <button
                        className="ghost"
                        onClick={generatePlan}
                        disabled={saving}
                        style={{ padding: "4px 12px", fontSize: 12 }}
                      >
                        {busy === "plan" ? "重新规划中..." : "重新规划路标蓝图"}
                      </button>
                    </div>

                    <h4 style={{ margin: "0 0 10px 0", color: "#f0f6fc" }}>
                      🔥 黄金前三章路标蓝图（Arc & Chapter Blueprint v3.0）：
                    </h4>
                    <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
                      {plan.chapters.map((ch: any) => (
                        <div
                          key={ch.chapter_no}
                          style={{
                            backgroundColor: "#0d1117",
                            border: "1px solid #30363d",
                            borderRadius: "8px",
                            padding: "14px",
                          }}
                        >
                          <div
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              alignItems: "center",
                              marginBottom: "8px",
                            }}
                          >
                            <strong style={{ color: "#f0f6fc", fontSize: "14px" }}>
                              第 {ch.chapter_no} 章：{ch.working_title || ch.title}
                            </strong>
                            <div style={{ display: "flex", gap: "6px" }}>
                              <Badge tone="accent">
                                {ch.estimated_turns ? `动态 ${ch.estimated_turns} 回合` : "动态回合"}
                              </Badge>
                              <Badge tone={ch.chapter_no === 1 ? "good" : "neutral"}>
                                {ch.chapter_no === 1 ? "立即开篇" : "蓝图就绪"}
                              </Badge>
                            </div>
                          </div>
                          <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "4px" }}>
                            <strong>🎯 核心叙事意图：</strong>
                            {ch.chapter_goal || ch.goal_text}
                          </div>
                          {ch.entry_premise && (
                            <div style={{ fontSize: "12px", color: "#8b949e", marginBottom: "4px" }}>
                              <strong>🏁 承接处境：</strong>
                              {ch.entry_premise}
                            </div>
                          )}
                          <div style={{ fontSize: "12px", color: "#c9d1d9", marginBottom: "8px" }}>
                            <strong>⚡ 局势对抗与时钟压力：</strong>
                            {ch.active_conflict_and_pressure || ch.conflict}
                          </div>

                          {/* 2~4 个有序必达路标 */}
                          {Array.isArray(ch.waypoints) && ch.waypoints.length > 0 && (
                            <div style={{ marginBottom: "8px" }}>
                              <div style={{ fontSize: "11px", color: "#58a6ff", fontWeight: 600, marginBottom: "4px" }}>
                                📍 必达路标清单（Waypoints · 取代固定Beat）：
                              </div>
                              <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                                {ch.waypoints.map((wp: any, wIdx: number) => (
                                  <div
                                    key={wp.waypoint_id || wIdx}
                                    style={{
                                      backgroundColor: "#161b22",
                                      padding: "6px 10px",
                                      borderRadius: "4px",
                                      borderLeft: "3px solid #58a6ff",
                                      fontSize: "11px",
                                    }}
                                  >
                                    <div style={{ color: "#f0f6fc" }}>
                                      <strong>路标 {wp.order || wIdx + 1}：</strong>
                                      {typeof wp === "string" ? wp : wp.objective}
                                    </div>
                                    {typeof wp === "object" && wp.tone_checkpoint && (
                                      <div style={{ color: "#d29922", marginTop: "2px" }}>
                                        🎭 调剂提示：{wp.tone_checkpoint}
                                      </div>
                                    )}
                                    {typeof wp === "object" && wp.unlocks_timeline_guard && (
                                      <div style={{ color: "#3fb950", marginTop: "2px" }}>
                                        🔓 触发解锁时间线禁区：{wp.unlocks_timeline_guard}
                                      </div>
                                    )}
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}

                          {ch.director_freedom_space && (
                            <div
                              style={{
                                backgroundColor: "#1f242c",
                                padding: "6px 10px",
                                borderRadius: "4px",
                                fontSize: "11px",
                                color: "#7ee787",
                                marginBottom: "8px",
                              }}
                            >
                              💡 <strong>导演自由发挥空间：</strong>
                              {ch.director_freedom_space}
                            </div>
                          )}

                          <div
                            style={{
                              backgroundColor: "#21262d",
                              padding: "6px 10px",
                              borderRadius: "4px",
                              fontSize: "12px",
                              color: "#e3b341",
                            }}
                          >
                            🪝 <strong>章末收敛钩子 (Exit Hook)：</strong>
                            {typeof ch.exit_hook === "object" && ch.exit_hook?.hook_target
                              ? `[${ch.exit_hook.hook_type}] ${ch.exit_hook.hook_target}`
                              : ch.hook_text}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {!plan && (
                  architecture?.design_status !== "confirmed" ? (
                    <div
                      style={{
                        border: "1px dashed #30363d",
                        borderRadius: 8,
                        padding: "16px 20px",
                        textAlign: "center",
                        color: "#8b949e",
                        fontSize: 13,
                      }}
                    >
                      🔒 请先在上方确认全书战略蓝图（叙事架构），确认锁定后系统将开放「黄金前三章路标蓝图」规划。
                    </div>
                  ) : (
                    <div
                      style={{
                        border: "1px dashed #30363d",
                        borderRadius: 8,
                        padding: "24px 20px",
                        textAlign: "center",
                      }}
                    >
                      <div style={{ fontSize: 14, fontWeight: 600, color: "#f0f6fc", marginBottom: 6 }}>
                        🔥 黄金前三章路标蓝图（Arc & Chapter Blueprint v3.0）
                      </div>
                      <div
                        style={{
                          fontSize: 12,
                          color: "#8b949e",
                          marginBottom: 16,
                          lineHeight: 1.6,
                          maxWidth: 640,
                          margin: "0 auto 16px auto",
                        }}
                      >
                        废除固定 7 Beat 微剧本。围绕开篇第一剧情单元（Arc 1），为前三章规划 2~4 个必达路标、动态场景回合预算、明确的导演自由发挥空间与商业收敛钩子。
                      </div>
                      <button
                        className="primary"
                        onClick={generatePlan}
                        disabled={saving}
                        style={{ padding: "8px 24px", fontSize: 13 }}
                      >
                        {busy === "plan" ? "正在规划黄金三章..." : "✨ 生成黄金三章路标蓝图"}
                      </button>
                    </div>
                  )
                )}

                {/* Bible Sync 增量补丁卡片 */}
                {biblePatch && (
                  <div
                    style={{
                      backgroundColor: "#161b22",
                      border: "1px solid #30363d",
                      borderRadius: 8,
                      padding: "14px 16px",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                      <span style={{ fontSize: 14, fontWeight: 600, color: "#58a6ff" }}>
                        🔄 Bible 受控增量同步（Bible Sync Patch）
                      </span>
                      <Badge tone="good">已自动合并</Badge>
                    </div>
                    <div style={{ fontSize: 12, color: "#8b949e", marginBottom: 10, lineHeight: 1.6 }}>
                      规划引入了新实体，已自动补录入圣经并生成了对应的人物护栏与规则。
                    </div>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))", gap: 8, fontSize: 12 }}>
                      <div style={{ background: "#0d1117", padding: "6px 10px", borderRadius: 4, border: "1px solid #21262d" }}>
                        👤 新增人物: <strong style={{ color: "#f0f6fc" }}>{biblePatch.new_characters?.length ?? 0}</strong>
                      </div>
                      <div style={{ background: "#0d1117", padding: "6px 10px", borderRadius: 4, border: "1px solid #21262d" }}>
                        🏰 新增势力: <strong style={{ color: "#f0f6fc" }}>{biblePatch.new_factions?.length ?? 0}</strong>
                      </div>
                      <div style={{ background: "#0d1117", padding: "6px 10px", borderRadius: 4, border: "1px solid #21262d" }}>
                        📍 新增地点: <strong style={{ color: "#f0f6fc" }}>{biblePatch.new_locations?.length ?? 0}</strong>
                      </div>
                      <div style={{ background: "#0d1117", padding: "6px 10px", borderRadius: 4, border: "1px solid #21262d" }}>
                        🗡️ 新增道具: <strong style={{ color: "#f0f6fc" }}>{biblePatch.new_key_items?.length ?? 0}</strong>
                      </div>
                    </div>
                  </div>
                )}

                {/* 建书就绪状态卡片 */}
                {plan && (
                  <div
                    style={{
                      backgroundColor: "#161b22",
                      border: "1px solid #238636",
                      borderRadius: 8,
                      padding: "16px 20px",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                      <div style={{ fontSize: 15, fontWeight: 600, color: "#3fb950" }}>
                        🚀 规划就绪，准备建书入库
                      </div>
                      <Badge tone="good">全部前置条件齐备</Badge>
                    </div>
                    <div style={{ fontSize: 12, color: "#8b949e", lineHeight: 1.6, marginBottom: 12 }}>
                      建书时将在同一数据库事务中持久化内核、圣经、初始状态、架构战略蓝图与章节路标蓝图，并确定性初始化运行时状态机（Runtime State v2.0，版本 0），随后直接进入导演台。
                    </div>
                    <div style={{ display: "flex", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
                      <div style={{ background: "#0d1117", padding: "6px 12px", borderRadius: 4, border: "1px solid #30363d", color: "#c9d1d9" }}>
                        🏛️ 架构战略蓝图: <strong style={{ color: "#58a6ff" }}>已确认</strong>
                      </div>
                      <div style={{ background: "#0d1117", padding: "6px 12px", borderRadius: 4, border: "1px solid #30363d", color: "#c9d1d9" }}>
                        📋 章节路标: <strong style={{ color: "#58a6ff" }}>{plan.chapters.length} 章蓝图就绪</strong>
                      </div>
                      <div style={{ background: "#0d1117", padding: "6px 12px", borderRadius: 4, border: "1px solid #30363d", color: "#7ee787" }}>
                        ⚖️ 结构性契约: <strong style={{ color: "#7ee787" }}>{structuralContract ? "已增量升级" : "基础契约就绪"}</strong>
                      </div>
                      <div style={{ background: "#0d1117", padding: "6px 12px", borderRadius: 4, border: "1px solid #30363d", color: "#7ee787" }}>
                        ⚡ 运行时状态机: <strong style={{ color: "#7ee787" }}>版本 0 待初始化</strong>
                      </div>
                    </div>
                  </div>
                )}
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
              {gate > 1 && (
                <button
                  className="ghost"
                  onClick={() => setGate((gate - 1) as Gate)}
                  disabled={saving}
                  style={{ padding: "8px 16px" }}
                >
                  ← 上一步
                </button>
              )}
            </div>
            <div style={{ display: "flex", gap: "10px" }}>
              <button
                className="primary"
                onClick={() => void footer.onClick()}
                disabled={footer.disabled}
                title={footer.title ?? ""}
                style={{ padding: "8px 20px" }}
              >
                {footer.label}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
