import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, sendSetupStateBeacon } from "../api";
import type {
  ArchitectureDocument,
  BibleDeltaPatch,
  ContractDocument,
  GenesisDocument,
  NovelBibleV0,
  OnboardingPlanResult,
  OpeningShot,
  OpeningProposal,
  OpeningStyle,
  POVMode,
  ProtagonistCore,
  StoryContractV2,
  StoryKernel,
  StoryScale,
  AuditReport,
  DocumentVersionEnvelope,
  ProjectDocPointer,
  VolumePlanDocument,
  WarningFixResult,
} from "../types";
import { Badge, Empty, errorText, isTaskCancelled, Notice, Spinner } from "./ui";
import { StageBlock, StageNav } from "./onboarding/StageBlock";
import {
  type Gate,
  OPTIONAL_STEPS,
  RAIL_STEPS,
  STEPS,
  stepTitle,
} from "./onboarding/steps";
import { StepStatusDot, stepStatusLabel } from "./onboarding/StepStatusDot";
import { ArchitectureCard, isArchitectureDocument } from "./ArchitectureCard";
import { BibleCard } from "./BibleCard";
import { ContractCard, isContractV2 } from "./ContractCard";
import { DocumentAuditPanel } from "./DocumentAuditPanel";
import { GateTitleBar, type GateDocumentActions } from "./GateTitleBar";
import { GenesisCard, isGenesisDocument } from "./GenesisCard";
import { KernelEditor } from "./KernelEditor";
import { OpeningConditionsCard } from "./OpeningConditionsCard";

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
    chapterWordTarget: 2500,
    povMode: "third_limited",
    openingStyle: "auto",
  },
  qidian: {
    storyScale: "long_50w_plus",
    wordCountTarget: 800000,
    chapterWordTarget: 2800,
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


/**
 * 后端 fail-closed 的「故事圣经还没补齐」。
 *
 * 返回缺口清单；不是这个错误就返回 null，交给调用方照常抛。作者可以显式放行，
 * 但必须先把缺什么摆在眼前——静默降级成「确认成功」正是这个闸门要防的事。
 */
function bibleClosureProblems(err: unknown): string[] | null {
  if (!(err instanceof ApiError) || err.code !== "HARD_VALIDATION_FAILED") return null;
  const details = err.details as { gate?: string; problems?: string[] } | undefined;
  if (details?.gate !== "bible_closure") return null;
  return Array.isArray(details.problems) ? details.problems : [];
}

/** 折叠状态下用一句话交代当前配置，不必展开也知道自己选了什么。 */
const POV_LABEL: Record<string, string> = {
  third_limited: "第三人称有限视角",
  first_person: "第一人称视角",
  third_multiple: "第三人称多视角",
  third_omniscient: "第三人称全知视角",
};

const SCALE_LABEL: Record<string, string> = {
  short_1_5w: "短篇 1~5 万字",
  novella_5_15w: "中短篇 5~15 万字",
  medium_15_50w: "中长篇 15~50 万字",
  long_50w_plus: "长篇连载 50 万字以上",
};

const OPENING_LABEL: Record<string, string> = {
  auto: "AI 智能推荐开局",
  chronological_from_zero: "顺叙·从零展开",
  crisis_in_medias_res: "突发危机·半路杀入",
  flashback_suspense: "倒叙悬念·预告逆转",
};

/** Bible 九个模块的展示名（顺序与后端 `BIBLE_MODULES` 一致）。 */
const BIBLE_MODULE_LABEL: Record<string, string> = {
  worlds: "世界",
  rules: "规则",
  power_systems: "能力体系",
  characters: "人物",
  relationships: "关系",
  factions: "势力",
  locations: "地点",
  items: "道具",
  mysteries: "谜题",
};

/**
 * 模块 -> 扩写波次。
 *
 * 单独重试的粒度是「波」而不是「模块」：Wave 1 是 Wave 2 的上下文基础，
 * 2A/2B/2C 之间才互不依赖。所以这里只用来把失败模块归并成要重跑的那几波。
 */
const BIBLE_WAVE_MODULES: Record<string, string[]> = {
  wave1: ["worlds", "rules", "power_systems"],
  wave2a: ["characters", "relationships"],
  wave2b: ["factions", "locations", "items"],
  wave2c: ["mysteries"],
};

const BIBLE_MODULE_TONE: Record<string, { color: string; label: string }> = {
  expanded: { color: "var(--good)", label: "已扩写" },
  blueprint: { color: "var(--warn)", label: "仅骨架" },
  pending: { color: "var(--muted)", label: "未开始" },
  failed: { color: "var(--bad)", label: "失败" },
  not_applicable: { color: "var(--muted)", label: "不适用" },
};

/**
 * 基调 / 避雷快捷标签。
 *
 * 为什么不只靠「创作约束」那个文本框：作者往往只写一句脑洞就点生成，
 * 模型于是自己挑基调——想要轻松搞笑，出来的却是沉重悲情。给一排可点的词，
 * 填它的成本接近零，而它进提示词之后就是硬约束。
 */
const TONE_TAG_OPTIONS = [
  "轻松幽默",
  "热血燃向",
  "悬疑紧张",
  "温情治愈",
  "冷峻写实",
  "爽快打脸",
  "细腻情感",
  "暗黑压抑",
];

const AVOID_TAG_OPTIONS = [
  "苦情绝症",
  "慢热说教",
  "主角圣母",
  "降智反派",
  "无脑龙傲天",
  "后宫堆砌",
  "大段设定说明",
  "强行虐主",
];

/** 一排可多选的标签。选中项高亮，再点一次取消。 */
function TagPicker({
  options,
  value,
  onChange,
  emptyHint,
}: {
  options: string[];
  value: string[];
  onChange: (next: string[]) => void;
  emptyHint: string;
}) {
  const toggle = (tag: string) =>
    onChange(value.includes(tag) ? value.filter((t) => t !== tag) : [...value, tag]);
  return (
    <div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
        {options.map((tag) => {
          const active = value.includes(tag);
          return (
            <button
              key={tag}
              type="button"
              onClick={() => toggle(tag)}
              style={{
                padding: "4px 10px",
                fontSize: 12,
                borderRadius: 999,
                cursor: "pointer",
                backgroundColor: active ? "rgba(201, 169, 107, 0.20)" : "transparent",
                border: `1px solid ${active ? "var(--accent)" : "var(--line)"}`,
                color: active ? "var(--accent)" : "var(--muted)",
              }}
            >
              {active ? "✓ " : ""}
              {tag}
            </button>
          );
        })}
      </div>
      <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 5 }}>
        {value.length > 0 ? `已选：${value.join("、")}` : emptyHint}
      </div>
    </div>
  );
}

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
  const constraints = record.narrative_constraints;
  if (typeof record.contract_version !== "string" || !constraints || typeof constraints !== "object") {
    return false;
  }
  // 每条规则都必须已经是**文档形状**（`rule` 是正文，`level` 是等级）。
  // 旧编译产物是 `rule_description` + `rule_type`：收下它只会得到一张
  // 正文全空的契约卡（甚至把整页渲染打崩），不如当作「还没编译」让作者重编。
  return Object.values(constraints as Record<string, unknown>).every((entries) =>
    Array.isArray(entries) &&
    entries.every((rule) => {
      if (!rule || typeof rule !== "object") return false;
      const item = rule as Record<string, unknown>;
      return typeof item.rule === "string" && typeof item.level === "string";
    }),
  );
}

/** 草稿里的开局镜头：`variation_axis` + 非空 `options`。 */
function isOpeningProposal(value: unknown): value is OpeningProposal {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    (record.variation_axis === "stage" ||
      record.variation_axis === "position" ||
      record.variation_axis === "manual") &&
    Array.isArray(record.options) &&
    record.options.length > 0
  );
}

export interface OnboardingV2PageProps {
  /** `null` 表示新建；有值表示回到这本「立项中」的书继续。 */
  projectId: string | null;
  onClose: () => void;
  onCreated: (projectId: string, firstChapterId: string) => void;
}

/** 舞台要素的类别 → 作者看得懂的叫法。与后端 `AffordanceKind` 一一对应。 */
const AFFORDANCE_LABEL: Record<string, string> = {
  exit: "出口（通常也是陷阱）",
  opportunity: "契机",
  pressure: "压迫",
  leverage: "筹码",
};

export function OnboardingV2Page({ projectId, onClose, onCreated }: OnboardingV2PageProps) {
  const [gate, setGate] = useState<Gate>(1);
  const [draftId, setDraftId] = useState<string | null>(projectId);
  const draftIdRef = useRef<string | null>(projectId);

  const [ideaText, setIdeaText] = useState("");
  const [platformId, setPlatformId] = useState("fanqie");
  const [genrePrimary, setGenrePrimary] = useState("");
  const [constraints, setConstraints] = useState("");
  /** 基调 / 避雷快捷标签：比自由文本更容易被作者填，也比"未指定"更能约束模型。 */
  const [toneTags, setToneTags] = useState<string[]>([]);
  const [avoidTags, setAvoidTags] = useState<string[]>([]);
  const [lengthPreset, setLengthPreset] = useState<LengthPreset>("standard");
  const [povMode, setPovMode] = useState<POVMode>("third_limited");
  const [storyScale, setStoryScale] = useState<StoryScale>("long_50w_plus");
  const [wordCountTarget, setWordCountTarget] = useState<number>(500000);
  const [chapterWordTarget, setChapterWordTarget] = useState<number>(2500);
  const [openingStyle, setOpeningStyle] = useState<OpeningStyle>("auto");

  const [kernel, setKernel] = useState<StoryKernel | null>(null);
  const [kernelProblems, setKernelProblems] = useState<string[]>([]);
  const [bible, setBible] = useState<NovelBibleV0 | null>(null);
  /** 三个开局镜头（草案，不落库）。 */
  const [openingProposal, setOpeningProposal] = useState<OpeningProposal | null>(null);
  /** 作者选定后落进开局包的 t=0 卡；有值即「开局已定」。 */
  const [chosenOpening, setChosenOpening] = useState<OpeningShot | null>(null);
  /**
   * 当前高亮的切入点（只选中，不执行）。生成只发生在下方「开始」按钮，
   * 点卡片或双击卡片都不会触发——作者要比较三个方案时不该误触就开跑。
   */
  const [openingPick, setOpeningPick] = useState<string | null>(null);
  /** Kernel 定的主角：身份/目标/代价 + Bible 定下的名字。下游一律引用它。 */
  const [openingProtagonist, setOpeningProtagonist] = useState<ProtagonistCore | null>(null);
  /** 作者否决过的舞台 / 冲突模式：重新生成时累积传回，避免换成同一张脸。 */
  const [openingAvoid, setOpeningAvoid] = useState<string[]>([]);
  /** 作者自己写的开局。与候选二选一，提交后实例化成一张卡。 */
  const [manualOpening, setManualOpening] = useState("");
  const [openingProblems, setOpeningProblems] = useState<Array<{ field?: string; issue: string }>>([]);
  const [genesis, setGenesis] = useState<GenesisDocument | null>(null);
  const [genesisProblems, setGenesisProblems] = useState<Array<{ field?: string; issue: string }>>([]);
  /**
   * 初始状态「需要重新校验」的原因（服务端算的）。
   *
   * 圣经骨架改过之后，旧初始状态描述的是一个已经不存在的世界。以前页面只看
   * 「有没有 genesis」，于是把它显示成已完成，作者直接跳到扩写。这里把服务端
   * 的判定原因原样带出来，作者才知道为什么被退回来。
   */
  const [genesisStaleReason, setGenesisStaleReason] = useState<string | null>(null);
  const [architecture, setArchitecture] = useState<ArchitectureDocument | null>(null);
  const [architectureProblems, setArchitectureProblems] = useState<Array<{ field?: string; issue: string }>>([]);
  const [plan, setPlan] = useState<OnboardingPlanResult | null>(null);
  const [volumePlan, setVolumePlan] = useState<VolumePlanDocument | null>(null);
  /** 卷结构生成的失败原因，就地显示（与 planError 同理）。 */
  const [volumePlanError, setVolumePlanError] = useState<string | null>(null);
  const [baselineContract, setBaselineContract] = useState<ContractDocument | null>(null);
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
    7: false,
  });

  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** 第一章局面卡的失败原因，就地显示在生成按钮下方（见 generatePlan）。 */
  const [planError, setPlanError] = useState<string | null>(null);
  /** 降级交付提示条是否已被作者关掉。每拿到新一份细纲就重置。 */
  const [planWarningsDismissed, setPlanWarningsDismissed] = useState(false);
  /** 作者终止任务后的中性提示。和 error 分开：终止不是故障。 */
  const [cancelNotice, setCancelNotice] = useState<string | null>(null);

  /**
   * 一步之内的阶段。`null` 表示「跟着数据自动走」——默认永远停在作者此刻该动手
   * 的那一个阶段；点了阶段切换条才会临时锁定成作者选的那个。
   */
  const [stage4Pick, setStage4Pick] = useState<"opening" | "genesis" | null>(null);
  const [stage6Pick, setStage6Pick] = useState<
    "architecture" | "opening" | "volume" | "build" | null
  >(null);
  /** 展开的章卡。默认只开第 1 章；现在也只有这一张。 */
  const [openChapters, setOpenChapters] = useState<number[]>([1]);
  /** 小说设定的创作控制配置：默认收起，摘要行已交代当前取值。 */
  const [showAdvConfig, setShowAdvConfig] = useState(false);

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
  //: v3 两阶段：每个模块走到哪一步。没有它，作者只能看到「某几个字段是空的」，
  //: 不知道该点哪一路重试，只能整份重生成——那会把已扩写好的模块再赌一次。
  const [bibleModules, setBibleModules] = useState<Record<string, string>>({});
  //: 生成/扩写过程中报出来的问题（哪一波没返回、骨架缺了哪个模块）。
  const [biblePipelineProblems, setBiblePipelineProblems] = useState<string[]>([]);
  const [isAuditingBible, setIsAuditingBible] = useState(false);
  const [bibleFix, setBibleFix] = useState<WarningFixResult | null>(null);
  const [isFixingBible, setIsFixingBible] = useState(false);
  /** 正在修硬冲突（和修软警告是两个独立按钮，各自转圈） */
  const [isFixingBibleConflicts, setIsFixingBibleConflicts] = useState(false);
  /** 确认被阻塞时，把审计面板闪一下——不然按钮看起来像没反应。 */
  const [auditPulse, setAuditPulse] = useState<"kernel" | "bible" | null>(null);

  const [kernelFix, setKernelFix] = useState<WarningFixResult | null>(null);
  const [isFixingKernel, setIsFixingKernel] = useState(false);
  const [isFixingKernelConflicts, setIsFixingKernelConflicts] = useState(false);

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
      // 审计结论存在服务端：刷新 / 切换步骤回来后从缓存恢复，不能让提示区凭空消失。
      // 内容改过时服务端返回 null，旧结论不会冒充当前状态。
      setKernelAudit(res.audit ?? null);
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
      // 与内核同理：刷新后从服务端审计缓存恢复提示区，过期的缓存不展示。
      setBibleAudit(res.audit ?? null);
      // 服务端那份 `projects.genesis` 才是权威：本地没有（例如上次生成失败、
      // 或从书架点回这本书）时补回来，作者不会看到「初始状态没了」。
      const serverGenesis = await api.getGenesis(id).catch(() => null);
      if (serverGenesis && isGenesisDocument(serverGenesis.document)) {
        setGenesis((prev) => prev ?? serverGenesis.document);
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
      // 手点按钮 = 「再查一遍」：跳过缓存，否则内容没变时会 0ms 返回旧结论，
      // 按钮看上去毫无反应。
      const rep = await api.auditDocument(id, "kernel", { force: true });
      setKernelAudit(rep);
      setKernelFix(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsAuditingKernel(false);
    }
  };

  const handleFixKernelWarnings = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    setError(null);
    setIsFixingKernel(true);
    try {
      const res = await api.fixDocumentWarnings(
        id,
        "kernel",
        kernelPointer?.working_version ?? 1,
      );
      setKernelFix(res.fix);
      setKernelEnvelope(res.envelope);
      setKernelPointer(res.pointer);
      if (res.envelope?.data && isKernelDocument(res.envelope.data)) {
        setKernel(res.envelope.data as StoryKernel);
      }
      if (res.fix.audit) setKernelAudit(res.fix.audit);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsFixingKernel(false);
    }
  };

  /**
   * 一键修复硬冲突。
   *
   * 硬冲突原来只有「报给你看」：作者得照着 issue 描述逐字改字段，改完再手动点
   * 一次审计才知道有没有改对。它和软警告走同一条后端流水线，这里只是换一个入口。
   */
  const handleFixKernelConflicts = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    setError(null);
    setIsFixingKernelConflicts(true);
    try {
      const res = await api.fixDocumentConflicts(
        id,
        "kernel",
        kernelPointer?.working_version ?? 1,
      );
      setKernelFix(res.fix);
      setKernelEnvelope(res.envelope);
      setKernelPointer(res.pointer);
      if (res.envelope?.data && isKernelDocument(res.envelope.data)) {
        setKernel(res.envelope.data as StoryKernel);
      }
      if (res.fix.audit) setKernelAudit(res.fix.audit);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsFixingKernelConflicts(false);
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
      // 同内核：看得见的按钮永远真的重跑一次。
      const rep = await api.auditDocument(id, "bible", { force: true });
      setBibleAudit(rep);
      setBibleFix(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsAuditingBible(false);
    }
  };

  const handleFixBibleWarnings = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    setError(null);
    setIsFixingBible(true);
    try {
      const res = await api.fixDocumentWarnings(
        id,
        "bible",
        biblePointer?.working_version ?? 1,
      );
      setBibleFix(res.fix);
      setBibleEnvelope(res.envelope);
      setBiblePointer(res.pointer);
      if (res.envelope?.data) setBible(res.envelope.data as NovelBibleV0);
      if (res.fix.audit) setBibleAudit(res.fix.audit);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsFixingBible(false);
    }
  };

  const handleFixBibleConflicts = async () => {
    const id = draftIdRef.current;
    if (!id) return;
    setError(null);
    setIsFixingBibleConflicts(true);
    try {
      const res = await api.fixDocumentConflicts(
        id,
        "bible",
        biblePointer?.working_version ?? 1,
      );
      setBibleFix(res.fix);
      setBibleEnvelope(res.envelope);
      setBiblePointer(res.pointer);
      if (res.envelope?.data) setBible(res.envelope.data as NovelBibleV0);
      if (res.fix.audit) setBibleAudit(res.fix.audit);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setIsFixingBibleConflicts(false);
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
        if (Array.isArray(drafts.tone_tags)) setToneTags(drafts.tone_tags.map(String));
        if (Array.isArray(drafts.avoid_tags)) setAvoidTags(drafts.avoid_tags.map(String));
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
        // 圣经与初始状态以服务端为准：报告里带的是 bible / genesis 两步的真实文档，
        // 而草稿里那两份可能还没写回（例如开局包刚生成、或上次请求在落草稿前失败），
        // 只看草稿会把已经生成的内容当成「没做过」。
        {
          const serverBible = (state.steps as Record<string, { document?: unknown }>).bible?.document;
          if (serverBible && typeof serverBible === "object") setBible(serverBible as NovelBibleV0);
          else if (drafts.bible) setBible(drafts.bible as NovelBibleV0);
          const serverGenesis = (state.steps as Record<string, { document?: unknown }>).genesis?.document;
          if (isGenesisDocument(serverGenesis)) setGenesis(serverGenesis);
          else if (isGenesisDocument(drafts.genesis)) setGenesis(drafts.genesis);
        }
        if (isContractDocument(drafts.contract)) {
          setBaselineContract(drafts.contract);
        } else if (isContractV2(drafts.contract)) {
          // 历史项目：旧形状只能当只读记录，不能作为可确认的契约。
          setStructuralContract(drafts.contract);
        }
        if (drafts.synced_bible) setSyncedBible(drafts.synced_bible as Record<string, unknown>);
        if (drafts.bible_patch) setBiblePatch(drafts.bible_patch as BibleDeltaPatch);
        if (isOpeningProposal(drafts.opening_proposal)) {
          setOpeningProposal(drafts.opening_proposal);
        }
        let chosenOpeningLoaded = false;
        if (isOpeningProposal(drafts.opening_conditions)) {
          // 开局已定：草稿里存的选卡（`OpeningSelection` 形状）就是那一份。
          const selection = drafts.opening_conditions as unknown as {
            options?: OpeningShot[];
            chosen_option_id?: string;
            manual_opening?: string;
            protagonist?: ProtagonistCore;
          };
          const options = selection.options ?? [];
          const chosen =
            options.find((o) => o.option_id === selection.chosen_option_id) ?? options[0] ?? null;
          if (chosen) {
            setChosenOpening(chosen);
            chosenOpeningLoaded = true;
          }
          if (typeof selection.manual_opening === "string") {
            setManualOpening(selection.manual_opening);
          }
          if (selection.protagonist && typeof selection.protagonist === "object") {
            setOpeningProtagonist(selection.protagonist as ProtagonistCore);
          }
        }
        if (isArchitectureDocument(drafts.architecture)) setArchitecture(drafts.architecture);
        if (drafts.plan) setPlan(drafts.plan as OnboardingPlanResult);
        if (drafts.volume_plan) setVolumePlan(drafts.volume_plan as VolumePlanDocument);

        const steps = state.steps as Record<
          string,
          {
            done?: boolean;
            status?: string;
            stale_reason?: string | null;
            phase?: string | null;
            audit_current?: boolean;
            document?: unknown;
          }
        >;
        const hasKernel = isKernelDocument(drafts.kernel);
        const bibleConfirmed = steps.bible?.done ?? false;
        const genesisStatus = steps.genesis?.status ?? (steps.genesis?.done ? "confirmed" : "missing");
        const genesisDone = genesisStatus === "confirmed";
        const loadedBible = drafts.bible as NovelBibleV0 | undefined;
        const blueprintDone = Boolean(
          drafts.bible_blueprint_ready ||
            bibleConfirmed ||
            (loadedBible &&
              ["blueprint_ready", "expanded", "confirmed"].includes(
                String(loadedBible.lifecycle_status || ""),
              )),
        );
        setGenesisStaleReason(steps.genesis?.stale_reason ?? null);
        // 第 3 步（开局镜头）完成 = 选了一个镜头，且开局包已经生成出 Bible 骨架。
        const openingSettled = Boolean(chosenOpeningLoaded && blueprintDone);
        setGateDone({
          1: Boolean(drafts.idea || state.project.seed_idea || hasKernel),
          2: steps.kernel?.done ?? false,
          3: openingSettled,
          4: genesisDone,
          5: bibleConfirmed,
          6: steps.contract?.done ?? Boolean(drafts.contract_confirmed),
          7: steps.planning?.done ?? false,
        });
        const next = state.next_step;
        setGate(
          next === "bible"
            ? // 服务端把「圣经还没确认」也算作 bible 这一步没做完，但确认动作现在
              // 长在 3B 的「下一步」上：回到第 3 步看结果、再点一下才确认并进契约。
              // 直接跳 4/5 会把作者丢进一个可选页面，主线反而断了。
              3
            : next === "genesis"
              ? 4
              : next === "contract"
                ? bibleConfirmed
                  ? 6
                  : 5
                : next === "planning"
                  ? 7
                  : next === null
                    ? 7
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

  /**
   * 确认被阻塞时把审计面板带到视野里并闪一下边框。
   *
   * 阻塞冲突只在 `DocumentAuditPanel` 里列一次就够了——那里每条都带字段名、
   * 原文和「套用建议值」按钮。顶上再抛一条同样内容的红条，只是把同一份清单
   * 说两遍，还把页面撑长。但不给任何反馈，作者点了确认会觉得按钮坏了，
   * 所以这里滚过去 + 闪边框。
   */
  const pulseAuditPanel = (which: "kernel" | "bible") => {
    document
      .getElementById(`audit-panel-${which}`)
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
    setAuditPulse(which);
    window.setTimeout(() => setAuditPulse(null), 1100);
  };

  const run = async (label: string, fn: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = label;
    setBusy(label);
    setError(null);
    setCancelNotice(null);
    try {
      await fn();
    } catch (err) {
      // 作者在任务面板里点了终止：这不是失败，别把它染成红色。
      if (isTaskCancelled(err)) {
        setCancelNotice("已终止，模型调用已中断。可以直接重新执行。");
      } else {
        setError(errorText(err));
      }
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
          tone_tags: toneTags,
          avoid_tags: avoidTags,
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
    toneTags,
    avoidTags,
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
          tone_tags: toneTags,
          avoid_tags: avoidTags,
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
    toneTags,
    avoidTags,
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
          tone_tags: toneTags,
          avoid_tags: avoidTags,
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
      // 第一屏的每一项都随请求走——少传一项，模型就少一条硬约束。
      const res = await api.proposeKernel(id, {
        raw_idea: ideaText,
        constraints,
        selected_genre: genrePrimary || undefined,
        tone_tags: toneTags,
        avoid_tags: avoidTags,
        platform_id: platformId,
        volume_tier: storyScale,
        target_total_words: wordCountTarget,
        target_chapter_words: chapterWordTarget,
        pov_mode: povMode,
        opening_preference: openingStyle,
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
      // 审计、同步都会改库里的工作版本；用这一份局部变量往后走，
      // 不要再用闭包里那份可能已经过期的 `kernel`。
      // 刷新后本地 pointer 可能还没加载完——不能因为它是 null 就跳过审计，
      // 否则「生成后刷新再点下一步」会绕过审计直接确认。以服务端当前工作版本为准。
      const fresh = await api.getDocumentEnvelope(id, "kernel");
      const freshData = fresh.envelope?.data;
      const current: StoryKernel =
        freshData && isKernelDocument(freshData) ? (freshData as StoryKernel) : kernel;
      setKernelEnvelope(fresh.envelope);
      setKernelPointer(fresh.pointer);
      const workingVersion = fresh.pointer.working_version;
      // 1. 语义审计与冲突防线
      {
        setIsAuditingKernel(true);
        try {
          const audit = await api.auditDocument(id, "kernel");
          setKernelAudit(audit);
          const latest = audit;
          if (audit.blocking_conflicts.length > 0) {
            // 审计现在只给「修改方案」（suggested_fix），不再给可直接写回的字段值。
            // 逐条套值会把一句修改说明写进字段；把问题交给面板与「一键修复硬冲突」，
            // 由引擎校验后写入，再复审。
            pulseAuditPanel("kernel");
            return;
          }
          if (latest.warnings.length > 0) {
            const proceed = window.confirm(
              `检测到提醒项：\n${latest.warnings.map((w) => w.issue).join("\n")}\n\n` +
                "可以用下方「一键修复软警告」自动改掉，也可以直接继续确认。\n\n是否继续确认？",
            );
            if (!proceed) return;
          }
        } finally {
          setIsAuditingKernel(false);
        }
        await api.confirmDocument(id, "kernel", workingVersion, true);
      }
      const res = await api.confirmArchitectureKernel(id, {
        kernel: current as unknown as Record<string, unknown>,
      });
      // 确认会把 proposed 批量升级为 confirmed；用服务端返回的那份覆盖本地状态，
      // 否则界面还挂着「待确认」，作者会以为确认没生效。
      const confirmed = (res as { kernel?: StoryKernel }).kernel;
      if (confirmed) setKernel(confirmed);
      // 确认即接受这份审计结论：旧警告不再属于待办。服务端随确认清掉缓存，
      // 这里同步清掉本地那份，回到这一步时不会再看到已经处理过的黄条。
      setKernelAudit(null);
      setKernelFix(null);
      setGateDone((prev) => ({ ...prev, 2: true }));
      setGate(3);
      await persist({ kernel: confirmed ?? current }, 3);
      await refreshKernelEnvelope();
    });

  /**
   * 重跑整包：换一张开局卡再生成 Bible 骨架 + Genesis。
   *
   * 圣经骨架不是在这里单独长的——它要照着开局卡立起来（主角名、在场配角、
   * 开局地点都是那张卡定的）。所以这里先退回选卡阶段，而不是单独重抽骨架。
   */
  const regenerateBible = () => {
    if (
      !window.confirm(
        "重新生成长圣经骨架要重新选定开局：当前这份圣经骨架与初始状态（包括你手动改过的部分）会被丢掉。继续？",
      )
    ) {
      return;
    }
    unlockOpening();
  };

  /**
   * 圣经扩写与补全：基于内核、已确认的初始状态（Genesis + 开局切入点）在骨架上扩写细节。
   *
   * 传空数组时后端跑全部四波；传子集时只跑那几波。不新建版本，所以已扩写好的
   * 模块不会被重抽。
   */
  const retryBibleWaves = (waves: string[]) =>
    run("bible-expand", async () => {
      if (!bible) throw new Error("还没有圣经骨架可以扩写。");
      const id = await ensureDraft();
      const res = await api.expandBible(id, {
        waves,
        kernel: (kernel ?? null) as Record<string, unknown> | null,
        genesis: (genesis ?? null) as Record<string, unknown> | null,
        opening_conditions: openingSelection as unknown as Record<string, unknown> | null,
      });
      const rawBible = (res as any)?.bible ?? res;
      const bibleData = res.lifecycle_status
        ? { ...rawBible, lifecycle_status: res.lifecycle_status }
        : rawBible;
      setBible(bibleData);
      setBibleModules(res.module_status ?? {});
      setBiblePipelineProblems(res.problems ?? []);
      setBibleAudit(null);
      // 扩写写的是新草稿（服务端会先把确认版复制一份），所以「已确认」这个
      // 结论作废：第 5 步的按钮要回到「确认完整圣经」，而不是直接放行到契约。
      setGateDone((prev) => ({ ...prev, 5: false }));
      await persist({ bible: bibleData }, 5);
      await refreshBibleEnvelope();
    });

  //: 还没跑完的波次：只要该波里有任何一个模块停在 failed / pending / blueprint，
  //: 这一波就值得单独重跑。全绿时为空数组，按钮不出现。
  const pendingBibleWaves = Object.entries(BIBLE_WAVE_MODULES)
    .filter(([, modules]) =>
      modules.some((m) =>
        ["failed", "pending", "blueprint"].includes(bibleModules[m] || ""),
      ),
    )
    .map(([wave]) => wave);

  /**
   * 骨架阶段只渲染骨架字段（扩写期字段折叠成一行「待扩写」）。
   *
   * 判据是**内容**而不是 `lifecycle_status`：刷新后本地拿的是文档信封，里面
   * 没有这个键，按它判会把已经扩写好的字段藏起来。也不按 gate 判——第 5 步
   * 刚进来还没点扩写时，文档仍然只有骨架，这时更该看到「待扩写」清单。
   */
  const bibleHasExpansion =
    (bible?.characters || []).some(
      (c) => String((c as { appearance?: string })?.appearance ?? "").trim() !== "",
    ) ||
    (bible?.mystery_registry || []).some(
      (m) => Array.isArray(m?.must_hide_until_reveal) && m.must_hide_until_reveal.length > 0,
    ) ||
    (bible?.power_systems || []).some(
      (p) => Array.isArray(p?.hard_rules) && p.hard_rules.length > 0,
    );

  const biblePhase: "skeleton" | "full" =
    bible?.phase === "expansion"
      ? "full"
      : bible?.phase === "skeleton"
        ? "skeleton"
        : bibleHasExpansion
          ? "full"
          : "skeleton";

  /**
   * 还需不需要扩写。与 `biblePhase` 用同一套判据：
   * `lifecycle_status` 在文档信封里可能缺失（旧草稿、旧信封），只认它会让
   * 「扩写已完成」的页面刷新后又退回「阶段 2 / 2：补全」，作者以为没生效。
   * 模块状态只知道某一路失败了；内容能证明扩写真的写进去了。
   *
   * 注意 `confirmed` 不在豁免之列：3B 的「下一步」确认的是最小骨架，确认后
   * lifecycle 是 confirmed 但扩写字段仍全空。把 confirmed 当作扩写完成会让
   * 左栏副标题误报「已扩写」、第 5 步主按钮跳过扩写。只认内容与 expanded。
   */
  const bibleNeedsExpansion =
    pendingBibleWaves.length > 0 ||
    (!bibleHasExpansion && bible?.lifecycle_status !== "expanded");

  /**
   * 第 3 步 → 创作契约：走之前把这版圣经确认掉。
   *
   * 3B 里已经全量展示过骨架与 t=0，作者点「下一步」就是认可这份；不确认的话，
   * 契约与建书引用的仍是一份「未确认草稿」，版本语义和下游依赖边都对不上。
   *
   * 这里走**信封确认**（`confirmDocument`）而不是 `confirmArchitectureBible`：
   * 后者会 `write_legacy_document` 另开一版、并把九个模块一律记成 `expanded`——
   * 对最小骨架来说这是谎报（规则/势力/谜题都还没写），还会白白多出一个版本。
   * 信封确认就地冻结当前这版，不动内容、不加版本号。
   *
   * 审计摊开在确认之前（与第 5 步 `confirmBible` 同一条防线）：以前这里直调
   * `confirmDocument`，服务端在确认内部跑审计、警告被 `ignore_warnings=true`
   * 吞掉、报告也不回传——作者点了「下一步」直接进契约，一条警告都没看见。
   * 预审与服务端确认审计共用同一份缓存，总共仍只跑一次模型调用。
   */
  const confirmBibleForContract = () =>
    run("confirm-bible", async () => {
      if (!bible) throw new Error("还没有故事圣经可以确认。");
      const id = await ensureDraft();
      // 与其它确认动作同理：刷新后本地 pointer 可能还没加载完，先取一份权威的。
      const fresh = await api.getDocumentEnvelope(id, "bible");
      setBibleEnvelope(fresh.envelope);
      setBiblePointer(fresh.pointer);
      const current = (fresh.envelope?.data as unknown as NovelBibleV0) ?? bible;
      if (fresh.envelope?.data) setBible(current);

      {
        setIsAuditingBible(true);
        try {
          const audit = await api.auditDocument(id, "bible");
          setBibleAudit(audit);
          if (audit.blocking_conflicts.length > 0) {
            pulseAuditPanel("bible");
            return;
          }
          if (audit.warnings.length > 0) {
            const proceed = window.confirm(`检测到提醒项：\n${audit.warnings.map((w) => w.issue).join("\n")}\n\n是否继续确认？`);
            if (!proceed) return;
          }
        } finally {
          setIsAuditingBible(false);
        }
      }
      await api.confirmDocument(id, "bible", fresh.pointer.working_version, true);
      setBibleAudit(null);
      setGateDone((prev) => ({ ...prev, 3: true, 4: true, 5: true }));
      await persist({ bible: current }, 6);
      await refreshBibleEnvelope();
      setGate(6);
    });

  const confirmBible = () =>
    run("confirm-bible", async () => {
      if (!bible) throw new Error("还没有圣经可以确认。");
      const id = await ensureDraft();
      // 与内核同理：刷新后本地 pointer 可能还没加载完，不能因此跳过审计。
      const fresh = await api.getDocumentEnvelope(id, "bible");
      const freshData = fresh.envelope?.data;
      const current: NovelBibleV0 = freshData ? (freshData as NovelBibleV0) : bible;
      setBibleEnvelope(fresh.envelope);
      setBiblePointer(fresh.pointer);
      if (freshData) setBible(current);
      {
        setIsAuditingBible(true);
        try {
          const audit = await api.auditDocument(id, "bible");
          setBibleAudit(audit);
          if (audit.blocking_conflicts.length > 0) {
            pulseAuditPanel("bible");
            return;
          }
          if (audit.warnings.length > 0) {
            const proceed = window.confirm(`检测到提醒项：\n${audit.warnings.map((w) => w.issue).join("\n")}\n\n是否继续确认？`);
            if (!proceed) return;
          }
        } finally {
          setIsAuditingBible(false);
        }
        await api.confirmDocument(id, "bible", fresh.pointer.working_version, true);
      }
      const changeReason = "开书第五步：作者确认完整小说圣经";
      const payload = current as unknown as Record<string, unknown>;
      try {
        await api.confirmArchitectureBible(id, payload, changeReason);
      } catch (err) {
        const problems = bibleClosureProblems(err);
        if (!problems) throw err;
        // 扩写期字段（硬边界 / 揭示保护 / 道具外观 / 人物外貌）没补齐。
        // 不静默放行：先让作者看见缺什么，再由他决定是回去补还是带着缺口走。
        const proceed = window.confirm(
          `故事圣经还有 ${problems.length} 处缺口，确认后正文只能现编：\n` +
            problems.map((p) => `· ${p}`).join("\n") +
            "\n\n建议先回上一步点「补齐剩余扩写」。\n\n仍然确认？",
        );
        if (!proceed) return;
        await api.confirmArchitectureBible(id, payload, changeReason, true);
      }
      // 确认即接受这份审计结论；旧警告不再属于待办（服务端随确认清掉缓存）。
      setBibleAudit(null);
      setBibleFix(null);
      setGateDone((prev) => ({ ...prev, 5: true }));
      setGate(6);
      await persist({ bible: current }, 6);
      await refreshBibleEnvelope();
    });

  // -----------------------------------------------------------------------
  // 第 3 步：开局设计（三个切入点或作者一句 → 一次生成圣经骨架 + 初始状态）
  // -----------------------------------------------------------------------
  /** 生成 3 个节奏不同的切入点；传 `avoid` 就是「换一批」。 */
  const proposeOpening = (avoid: string[] = []) =>
    run("opening", async () => {
      if (!kernel) throw new Error("先确认故事内核：开局要按主角的身份与目标来设计。");
      const id = await ensureDraft();
      const res = await api.proposeOpeningOptions(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        preferences: [],
        avoid,
        opening_style: openingStyle,
      });
      setOpeningProposal(res.proposal);
      // 换了一批就是三张新卡：旧的选中高亮不能跟着 option_id（A/B/C）偷渡过来。
      setOpeningPick(null);
      setOpeningAvoid(avoid);
      setOpeningProblems(
        (Array.isArray(res.problems) ? res.problems : []).map((p) =>
          typeof p === "string" ? { issue: p } : { field: p?.field, issue: p?.issue ?? "" },
        ),
      );
      // 候选不落库，但存进草稿：刷新后作者不用重新抽。
      await persist({ opening_proposal: res.proposal }, 3);
    });

  /**
   * 作者选定后一次生成开局包：最小 Bible 骨架 + Genesis。
   *
   * 这一步是长请求，但服务端只有**一次**模型调用（同一份 JSON 里先写 bible、
   * 再写 genesis）。三份产物由服务端各自落库，这里只把结果同步进本地草稿与
   * 界面状态。
   */
  const generateOpeningPack = (
    payload: { option?: OpeningShot; manual?: string },
    // 首次生成与「在 3B 里重跑」发的是同一个请求，差别只在跑完停在哪：
    // 生成完**停在 3B**：这里就是这一步的终点，结果全摊在眼前，作者点「下一步」
    // 才会确认这份圣经并进创作契约。生成完就自动跳走，等于不让人看结果。
  ) =>
    run("opening-pack", async () => {
      if (!kernel) throw new Error("先确认故事内核。");
      const id = await ensureDraft();
      const res = await api.generateOpeningPack(id, {
        option: payload.option ?? null,
        manual_opening: payload.manual?.trim() || null,
        kernel: kernel as unknown as Record<string, unknown>,
        opening_style: openingStyle,
        variation_axis: payload.manual ? "manual" : openingProposal?.variation_axis ?? "stage",
      });
      const bibleData = res.bible_lifecycle
        ? { ...res.bible, lifecycle_status: res.bible_lifecycle }
        : res.bible;
      setBible(bibleData as unknown as NovelBibleV0);
      setBibleModules({});
      setBiblePipelineProblems(res.bible_problems ?? []);
      setChosenOpening(res.chosen);
      setOpeningProtagonist(res.selection?.protagonist ?? null);
      setManualOpening(res.selection?.manual_opening ?? payload.manual ?? "");
      // 视角清单保留在草稿里，但界面上不再把它当成「候选重新出现」：
      // 选中的镜头由 `chosenOpening` 决定，下一步的「换一批」重新抽即可。
      setOpeningProposal((prev) =>
        prev ?? {
          variation_axis: res.selection.variation_axis,
          options: res.selection.options,
        },
      );
      setGenesis(res.genesis as unknown as GenesisDocument);
      setGenesisProblems(
        (Array.isArray(res.problems) ? res.problems : []).map((p) =>
          typeof p === "string" ? { issue: p } : { field: p?.field, issue: p?.issue ?? "" },
        ),
      );
      // Genesis 与骨架是一次生成的，旧的「需重新校验」到此解除。
      setGenesisStaleReason(null);
      setBibleAudit(null);
      // 骨架换了一版，第 5 步的扩写结果对应的是上一版：一律标回未完成。
      setGateDone((prev) => ({ ...prev, 3: true, 4: true, 5: false }));

      const payloadSelection = {
        opening_conditions_version: res.selection.opening_conditions_version,
        variation_axis: res.selection.variation_axis,
        options: res.selection.options,
        chosen_option_id: res.selection.chosen_option_id,
        manual_opening: res.selection.manual_opening,
        confirmed: true,
      };
      await persist(
        {
          bible: bibleData,
          bible_blueprint_ready: false,
          opening_conditions: payloadSelection,
          genesis: res.genesis,
        },
        // 生成完仍站在第 3 步（3B 就是结果页），草稿也存 3：刷新后服务端会按
        // 「圣经还没确认」把作者送回这里，两边不能一个说 3 一个说 4。
        3,
      );
      // 骨架要以「工作草稿」的身份进版本体系，否则审计与扩写拿不到它。
      await api.resetDocumentDraft(id, "bible", bibleData as unknown as Record<string, any>);
      await refreshBibleEnvelope();
    });

  /**
   * 换一批切入点：把这一批的切入时刻与画面当作「已否决」传回去，避免换出同一张脸。
   *
   * avoid 必须是「上一次结果里的切入点」，所以在重抽前先拼好，不能读 `openingAvoid`
   * 之后又被 `setOpeningAvoid` 覆盖成空——那样第二次点「换一批」等于第一次。
   */
  const regenerateOpenings = () => {
    const seen = new Set(openingAvoid);
    for (const opt of openingProposal?.options ?? []) {
      if (opt.when) seen.add(opt.when);
      if (opt.preview) seen.add(opt.preview);
    }
    void proposeOpening([...seen].slice(0, 24));
  };

  /**
   * 在 3B 里重跑整包：切入点不变，把圣经骨架与 t=0 初始状态重生成一遍。
   *
   * 它和标题栏那个「重新生成」（按新开局重来，会把人踢回 3A 重选切入点）不是
   * 一回事：这里镜头是定住的，换的只是模型这一次的手气。所以文案要说清楚覆盖
   * 的是什么——否则作者会以为只是「再看一遍」。
   *
   * 版本怎么走取决于这份草稿确认过没有：没确认就地覆盖（不进历史），确认过才
   * 另存一版。文案得跟着分叉，不能一律说「旧版还在历史里」——第 3 步的骨架
   * 本来就没确认过，说它在历史里等于骗人。
   */
  const regenerateOpeningStage = () => {
    if (!chosenOpening) return;
    const confirmedBaseline = bibleEnvelope?.lifecycle_status === "confirmed";
    const versionNote = confirmedBaseline
      ? "当前这份已确认，会另存为新一版，旧版仍留在版本历史里"
      : "当前这份还没确认，会被直接覆盖，不留历史版本";
    if (
      !window.confirm(
        `重新生成会按当前切入点重跑圣经骨架与 t=0 初始状态：你手动改过的地方不会带过去，${versionNote}；「圣经扩写」那一步也要重新跑。继续？`,
      )
    ) {
      return;
    }
    // 手写开局按作者那句话重跑：上次从这句话推出来的镜头只是结果，不是约束，
    // 把它当成固定选项传回去，等于每次重跑都在抄上一版的答案。
    void generateOpeningPack(
      manualOpening.trim() ? { manual: manualOpening } : { option: chosenOpening },
    );
  };

  const unlockOpening = () => {
    // 已经铺开舞台时改选，等于按新开局重跑圣经与初始状态：先说清楚会覆盖什么。
    if (
      genesis &&
      !window.confirm(
        "换一个切入点会按新开局重新生成故事圣经与初始状态，当前这份（包括手动改过的部分）会被覆盖。继续？",
      )
    ) {
      return;
    }
    setChosenOpening(null);
    setOpeningPick(null);
    setOpeningProtagonist(null);
    setGenesis(null);
    setGenesisProblems([]);
    setGateDone((prev) => ({ ...prev, 3: false, 4: false, 5: false }));
    void persist({ opening_conditions: null, genesis: null }, 3);
    setGate(3);
  };

  /**
   * 重新生成初始状态（只重跑 Genesis，不动 Bible 骨架）。
   *
   * 圣经骨架改过之后，旧初始状态是「一个不存在的世界」的底片——必须按当前
   * 骨架重新生成一份，确认后它才会重新生效。
   */
  const generateGenesis = () =>
    run("genesis", async () => {
      if (!kernel || !bible) throw new Error("先确认内核与圣经。");
      if (!chosenOpening) throw new Error("开局还没选定：请先在「开局设计」选一个开局。");
      const id = await ensureDraft();
      const res = await api.generateGenesis(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        opening_conditions: {
          variation_axis: openingProposal?.variation_axis ?? "stage",
          options: [chosenOpening],
          chosen_option_id: chosenOpening.option_id,
          confirmed: true,
        },
      });
      setGenesis(res.document);
      setGenesisProblems(Array.isArray(res.problems) ? res.problems : []);
      setGenesisStaleReason(null);
      await persist({ genesis: res.document }, 4);
    });

  const confirmGenesis = () =>
    run("confirm-genesis", async () => {
      if (!genesis) throw new Error("还没有初始状态可以确认。");
      const id = await ensureDraft();
      const res = await api.confirmArchitectureGenesis(
        id,
        genesis as unknown as Record<string, unknown>,
        chosenOpening
          ? ({
              variation_axis: openingProposal?.variation_axis ?? "stage",
              options: [chosenOpening],
              chosen_option_id: chosenOpening.option_id,
              confirmed: true,
            } as unknown as Record<string, unknown>)
          : null,
      );
      const doc = res.genesis;
      if (isGenesisDocument(doc)) {
        setGenesis(doc);
        await persist({ genesis: doc }, 4);
      }
      setGenesisStaleReason(null);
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
        opening_conditions: (openingSelection ?? {}) as unknown as Record<string, unknown>,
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
        opening_conditions: openingSelection as unknown as Record<string, unknown> | null,
      });
      if (isArchitectureDocument(res.document)) {
        setArchitecture(res.document);
      } else if (res.document && typeof res.document === "object") {
        setArchitecture(res.document as unknown as ArchitectureDocument);
      }
      setArchitectureProblems(Array.isArray(res.problems) ? res.problems : []);
      await persist({ architecture: res.document ?? architecture }, 6);
    });

  /**
   * 重新生成战略架构：草案直接覆盖，已确认先退回草案。
   *
   * 「确认即冻结」保护的是下游（细纲、卷结构、章节）。所以重新生成必须先
   * 明确告诉作者哪些东西会作废：7B/7C 草稿会被清空，已经增量同步进圣经的
   * 实体不会自动删除（同步只增不删），需要作者自己处理。
   */
  const regenerateArchitecture = () => {
    if (busyRef.current) return;
    const confirmed = architecture?.design_status === "confirmed";
    const message = confirmed
      ? "重新生成会先解锁当前已确认的战略架构。\n\n" +
        "已生成的第一章局面卡与卷结构草稿将作废，需要重新规划；已同步进故事圣经的实体不会自动删除（同步只增不删），需要你自行核对。\n\n继续？"
      : "重新生成会覆盖当前草案，确定继续？";
    if (!window.confirm(message)) return;
    run("architecture", async () => {
      if (!kernel || !bible || !genesis) throw new Error("先确认内核、圣经与初始状态。");
      const id = await ensureDraft();
      if (confirmed) {
        await api.reopenArchitecture(id);
        setPlan(null);
        setVolumePlan(null);
        setPlanWarningsDismissed(false);
      }
      const res = await api.generateArchitecture(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        contract: (baselineContract ?? null) as unknown as Record<string, unknown> | null,
        opening_conditions: (openingSelection ?? {}) as unknown as Record<string, unknown>,
        genesis: genesis as unknown as Record<string, unknown>,
      });
      setArchitecture(res.document);
      setArchitectureProblems(Array.isArray(res.problems) ? res.problems : []);
      setStage6Pick("architecture");
      await persist(
        confirmed
          ? { architecture: res.document, plan: null, volume_plan: null }
          : { architecture: res.document },
        6,
      );
    });
  };

  const generatePlan = () =>
    run("plan", async () => {
      setPlanError(null);
      if (!bible) throw new Error("先确认圣经。");
      if (!architecture || architecture.design_status !== "confirmed") {
        throw new Error("叙事架构还没确认：细纲只能落在已确认的结构里。");
      }
      const id = await ensureDraft();
      let res;
      try {
        res = await api.generateStoryPlan({
          title: (kernel?.story_premise ?? "").slice(0, 60),
          genre_primary: genrePrimary,
          platform_id: platformId,
          world_bible: (syncedBible || bible) as typeof bible,
          characters: ((syncedBible?.characters as typeof bible.characters) || bible.characters),
          length_preset: lengthPreset,
          project_id: id,
          opening_conditions: (openingSelection ?? {}) as unknown as Record<string, unknown>,
          genesis: (genesis ?? {}) as unknown as Record<string, unknown>,
          architecture: architecture as unknown as Record<string, unknown>,
          contract: (baselineContract ?? {}) as unknown as Record<string, unknown>,
        });
      } catch (e) {
        // 这一步常常要跑十几分钟，失败时错误横幅在页面最上方，而按钮在很下面——
        // 作者的观感是「点了没反应」。所以就地再显示一份。
        // 作者主动终止的除外：那不是「规划失败」，顶部会走中性提示。
        if (!isTaskCancelled(e)) setPlanError(errorText(e));
        throw e;
      }
      setPlan(res);
      setPlanWarningsDismissed(false);
      // 停在「第一章局面卡」：作者刚拿到它，默认应该看得见它。
      setStage6Pick("opening");
      await persist({ plan: res, length_preset: lengthPreset }, 6);
      void performBibleSync(architecture, res);
    });

  /**
   * 卷结构与第一卷章节骨架。
   *
   * 必须排在第一章局面卡之后：骨架要从「第一个没有细纲的章」起，也要避免和它打架。
   * 它只吃已确认的架构——卷划分的依据是弧，不是模型对创意的二次想象。
   */
  const generateVolumePlan = () =>
    run("volume-plan", async () => {
      setVolumePlanError(null);
      if (!architecture || architecture.design_status !== "confirmed") {
        throw new Error("叙事架构还没确认：卷划分必须基于已确认的单元弧。");
      }
      try {
        const res = await api.generateVolumePlan({
          architecture: architecture as unknown as Record<string, unknown>,
          planned_chapters: (plan?.chapters ?? []).map((ch) => ({
            chapter_no: ch.chapter_no,
            title: ch.title || (ch as { working_title?: string }).working_title,
            goal: ch.goal_text || (ch as { chapter_goal?: string }).chapter_goal,
          })),
          story_scale: storyScale,
          word_count_target: wordCountTarget,
          chapter_word_target: chapterWordTarget,
          project_id: draftIdRef.current,
        });
        setVolumePlan(res);
        setStage6Pick("volume");
        await persist({ volume_plan: res }, 6);
      } catch (e) {
        setVolumePlanError(errorText(e));
        throw e;
      }
    });

  const compileBaselineContract = () =>
    run("compile-contract", async () => {
      if (!kernel || !bible || !genesis) throw new Error("先确认内核、圣经与初始状态。");
      const id = await ensureDraft();
      const res = await api.compileContractBaselineV2(id, {
        kernel: kernel as unknown as Record<string, unknown>,
        bible: bible as unknown as Record<string, unknown>,
        genesis: genesis as unknown as Record<string, unknown>,
        opening: (openingSelection ?? {}) as unknown as Record<string, unknown>,
      });
      setBaselineContract(res.contract);
      setContractProblems((res.problems ?? []).map((p) => p.issue));
      await persist({ contract: res.contract }, 6);
    });

  const confirmBaselineContract = () =>
    run("confirm-contract", async () => {
      if (!baselineContract) throw new Error("请先编译基础创作契约。");
      const id = await ensureDraft();
      await api.confirmContractStep(id, baselineContract as unknown as Record<string, unknown>);
      setGateDone((prev) => ({ ...prev, 6: true }));
      await persist({ contract: baselineContract, contract_confirmed: true }, 6);
      setGate(7);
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
      // 契约不再做「基础 → 结构性」二次升级：新契约是八类行为规则，
      // 圣经增量只能改圣经，不能顺手重写规则。同步结果单独落盘即可。
      await persist(
        {
          synced_bible: syncRes.updated_bible,
          bible_patch: syncRes.patch,
        },
        5,
      );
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
        opening_conditions: openingSelection,
        genesis,
        architecture,
        // 卷结构没生成也能建书（服务端退回「一卷 + plan.volume_goal」），
        // 但生成了就按它逐卷写 goals，后续每章才有真正的父目标可挂。
        volume_plan: volumePlan,
        contract: (structuralContract || baselineContract) as unknown as Record<string, unknown>,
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
    if (target === 3) return gateDone[2] || Boolean(bible) || Boolean(chosenOpening);
    if (target === 4) return gateDone[3] || Boolean(chosenOpening) || Boolean(genesis);
    if (target === 5) {
      return (
        gateDone[4] ||
        Boolean(
          bible &&
            (bible.lifecycle_status === "expanded" || bible.lifecycle_status === "confirmed"),
        )
      );
    }
    // 第 4/5 步不在主线上：有圣经与初始状态就能直接进契约（编译只认这三样）。
    if (target === 6) {
      return (
        gateDone[5] ||
        Boolean(structuralContract) ||
        Boolean(baselineContract) ||
        Boolean(bible && genesis)
      );
    }
    if (target === 7) return gateDone[6] || Boolean(architecture) || Boolean(plan);
    return false;
  };

  const visitStep = (target: Gate) => {
    if (busyRef.current || !canVisit(target)) return;
    // 换步就把阶段选择清空：重新进来时默认停在此刻该动手的那一阶段。
    setStage4Pick(null);
    setStage6Pick(null);
    setGate(target);
  };

  const currentStep =
    gate === 5
      ? {
          ...(STEPS.find((s) => s.gate === 5) ?? STEPS[0]),
          heading: "圣经扩写与终审 (Bible Expansion)",
          desc: "基于已确认的初始状态补齐外貌、声线、道具细节、三层揭示路径与常识基线，终审后锁定。",
        }
      : STEPS.find((s) => s.gate === gate) ?? STEPS[0];

  // -----------------------------------------------------------------------
  // 阶段化：一步之内只展开「此刻该动手的那一个」
  // -----------------------------------------------------------------------
  const openingReady = Boolean(chosenOpening && bible);
  /**
   * 送给下游（扩写 / 架构 / 建书）的开局选择：单卡 + 确认。
   *
   * 主角也跟着走：身份与目标来自 Kernel，名字由 Bible 回填。少这一份，下游
   * 只能从 Bible 重新猜「谁是主角」——而 Bible 里他不一定还叫同一个身份。
   */
  const openingSelection = chosenOpening
    ? {
        opening_conditions_version: openingProposal?.opening_conditions_version,
        variation_axis: openingProposal?.variation_axis ?? "stage",
        options: [chosenOpening],
        chosen_option_id: chosenOpening.option_id,
        manual_opening: manualOpening.trim(),
        protagonist: openingProtagonist,
        confirmed: true,
      }
    : null;

  /**
   * 开局设计里的「开始」：候选与手写二选一，最后动过的那个说了算。
   *
   * - 点候选卡 → 高亮这张卡，按它开始；输入框里的旧文字先留着，一点就清空太狠。
   * - 在输入框里打字 / 聚焦输入框 → 取消候选高亮，按手写开始。
   *
   * 按钮文案跟着这个结论走，作者不用猜「点了会发生什么」。
   */
  const manualText = manualOpening.trim();
  const pickedShot = openingProposal?.options.find((o) => o.option_id === openingPick) ?? null;
  const startMode: "shot" | "manual" | null = pickedShot
    ? "shot"
    : manualText
      ? "manual"
      : null;
  const startReady = startMode !== null && !chosenOpening && !busy;
  const startLabel =
    startMode === "shot" && pickedShot
      ? `按照切入点 ${pickedShot.option_id} 开始`
      : startMode === "manual"
        ? "按照自定义切入点开始"
        : "先选切入点或写一句";

  const startOpening = () => {
    if (!startReady) return;
    if (pickedShot) void generateOpeningPack({ option: pickedShot });
    else if (manualText) void generateOpeningPack({ manual: manualText });
  };

  /**
   * 第 4 步里「初始状态」这一阶段该不该展开。
   *
   * 看的是 Genesis 本身，不是 Bible：只按 Bible 判，Genesis 生成失败时页面会停在
   * 名字是「初始世界状态」、内容是圣经骨架摘要的阶段块上，作者以为系统只生了骨架。
   */
  const autoStage4: "opening" | "genesis" = genesis ? "genesis" : "opening";
  const stage4 = stage4Pick ?? autoStage4;

  const archConfirmed = architecture?.design_status === "confirmed";
  // 建书不再单列「黄金三章」：架构确认后直接排**第一章**的局面卡，
  // 第 2 章起在导演台里按实际发生的事现场排。
  const autoStage6: "architecture" | "opening" | "volume" | "build" = !archConfirmed
    ? "architecture"
    : !plan
      ? "opening"
      : !volumePlan
        ? "volume"
        : "build";
  const stage6 = stage6Pick ?? autoStage6;

  const toggleChapter = (no: number) =>
    setOpenChapters((prev) => (prev.includes(no) ? prev.filter((n) => n !== no) : [...prev, no]));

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
        label: "下一步：故事圣经 →",
        onClick: () => setGate(3),
        disabled: false,
      };
    }

    if (gate === 3) {
      // 还没选开局：先抽候选（或写一段自己的）。
      if (!chosenOpening && !openingProposal) {
        return {
          label: busy === "opening" ? "正在设计切入点..." : "下一步：设计开局切入点 →",
          onClick: () => proposeOpening(),
          disabled: saving,
        };
      }
      // 开局已定后，下一次点击就是生成整包；生成完停在 3B 看结果。
      if (!openingReady) {
        return {
          label: busy === "opening-pack" ? "正在生成故事圣经与初始状态..." : "下一步：生成故事圣经与初始状态 →",
          onClick: () => (chosenOpening ? generateOpeningPack({ option: chosenOpening }) : undefined),
          disabled: saving || !chosenOpening,
        };
      }
      // 3B 就是这一步的终点：确认这份圣经，直接进创作契约。
      // 第 4/5 步（复核 / 扩写）不在主线上，想提前做从左侧补充入口进。
      return {
        label: busy === "confirm-bible" ? "正在确认故事圣经..." : "下一步：创作契约 →",
        onClick: confirmBibleForContract,
        disabled: saving,
      };
    }

    if (gate === 4) {
      if (!genesis || genesisStaleReason) {
        // 圣经骨架改过之后，旧初始状态是「一个不存在的世界」的底片：不能直接
        // 确认，必须先按当前骨架重新生成一份。
        return {
          label:
            busy === "genesis"
              ? "正在按当前圣经重新生成..."
              : genesisStaleReason
                ? "圣经骨架已更新：重新生成初始状态 →"
                : "下一步：生成初始状态 →",
          onClick: generateGenesis,
          disabled: saving || !chosenOpening,
        };
      }
      if (!gateDone[4]) {
        return {
          label: busy === "confirm-genesis" ? "正在校验并确认..." : "确认初始状态，去补全故事圣经 →",
          onClick: confirmGenesis,
          disabled: saving,
        };
      }
      return {
        label: "下一步：补全故事圣经 →",
        onClick: () => setGate(5),
        disabled: false,
      };
    }

    if (gate === 5) {
      if (!bible) {
        return {
          label: "回到「开局设计」，先生成故事圣经 →",
          onClick: () => setGate(3),
          disabled: saving,
        };
      }
      if (bibleNeedsExpansion) {
        return {
          label: busy === "bible-expand" ? "正在对齐初始状态扩写圣经..." : "下一步：基于初始状态扩写圣经 →",
          onClick: () => retryBibleWaves(pendingBibleWaves),
          disabled: saving,
        };
      }
      if (!gateDone[5]) {
        return {
          label: busy === "confirm-bible" ? "正在终审确认..." : "确认完整圣经，进入创作契约 →",
          onClick: confirmBible,
          disabled: saving,
        };
      }
      return {
        label: "下一步：创作契约 →",
        onClick: () => setGate(6),
        disabled: false,
      };
    }

    if (gate === 6) {
      if (!baselineContract) {
        return {
          label: busy === "compile-contract" ? "正在编译创作契约..." : "下一步：编译创作契约 →",
          onClick: compileBaselineContract,
          disabled: saving,
        };
      }
      if (!gateDone[6]) {
        return {
          label: busy === "confirm-contract" ? "正在确认契约..." : "确认创作契约，进入规划 →",
          onClick: confirmBaselineContract,
          disabled: saving,
        };
      }
      return {
        label: "下一步：规划与建书 →",
        onClick: () => setGate(7),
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
        label: busy === "plan" ? "正在排第一章局面卡..." : "下一步：生成第一章局面卡 →",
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

  /**
   * 版本状态与文档级动作只属于内核与圣经这两步：其余步骤手上没有一份可审计、
   * 可回退的文档版本，标题栏就只是标题栏。
   *
   * 第 3 步（开局设计）的「重新生成」已经搬进 3B 正文：那里才看得见圣经骨架与
   * 初始状态长什么样，按钮摆在被覆盖的东西旁边，作者不用猜它会动哪些数据。
   * 标题栏这一步只留版本徽标与语义审计。
   */
  const gateDocument: GateDocumentActions | undefined =
    gate === 2 && kernel
      ? {
          pointer: kernelPointer,
          envelope: kernelEnvelope,
          isRegenerating: busy === "kernel",
          regenerateDisabled: saving,
          isAuditing: isAuditingKernel,
          regenerateHint:
            "基于「小说设定」的原始创意与偏好重新推炼全部内核数据，并覆盖当前草稿。",
          onRegenerate: () => {
            if (
              window.confirm(
                "确定要重新生成故事内核吗？这将由 AI 重新推炼并覆盖当前的所有内核数据。",
              )
            ) {
              generateKernel();
            }
          },
          onDiscardDraft: handleDiscardKernelDraft,
          onRunAudit: handleAuditKernel,
        }
      : (gate === 3 || gate === 5) && bible
        ? {
            pointer: biblePointer,
            envelope: bibleEnvelope,
            isRegenerating: busy === "bible",
            regenerateDisabled: saving,
            isAuditing: isAuditingBible,
            regenerateHint:
              "重新生成圣经骨架会覆盖当前这份未确认的草案（包括手动修改过的字段）。",
            // 第 3 步的重新生成在 3B 里（`regenerateOpeningStage`），这里不重复
            // 给入口：同一个动作摆两处，两处的确认文案还说的不是一件事。
            onRegenerate:
              gate === 5
                ? () => {
                    if (
                      window.confirm(
                        "确定要重新生成小说圣经骨架草案吗？当前这份草案（包括你手动改过的部分）会被丢掉。",
                      )
                    ) {
                      regenerateBible();
                    }
                  }
                : undefined,
            onDiscardDraft: handleDiscardBibleDraft,
            onRunAudit: handleAuditBible,
          }
        : undefined;

  /**
   * 模块扩写进度挂在圣经概览卡里，不再另起一块堆在正文最下方。
   *
   * 原来它是独立面板、位置在整份圣经之后——骨架期九个模块全「未开始」，
   * 作者要滚过几千字的设定才看得到「其实还没跑扩写」，顺序完全是反的。
   *
   * 现在只列**还需要处理的**模块：九个都写完时收成一行「全部已扩写」，
   * 不再排九个同样的绿点占掉一整行。
   */
  const bibleModuleEntries = Object.entries(BIBLE_MODULE_LABEL).map(([key, label]) => {
    const state = bibleModules[key] || "pending";
    return { key, label, state, tone: BIBLE_MODULE_TONE[state] ?? BIBLE_MODULE_TONE.pending };
  });
  const bibleExpandedCount = bibleModuleEntries.filter((m) => m.state === "expanded").length;
  const bibleAllExpanded =
    bibleModuleEntries.length > 0 &&
    bibleModuleEntries.every((m) => m.state === "expanded" || m.state === "not_applicable");
  const biblePendingModules = bibleModuleEntries.filter(
    (m) => m.state !== "expanded" && m.state !== "not_applicable",
  );

  const bibleStatusStrip =
    bibleModuleEntries.length > 0 || biblePipelineProblems.length > 0 ? (
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 6,
          paddingTop: 8,
          borderTop: "1px solid var(--line-soft)",
        }}
      >
        <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ fontSize: 11, color: "var(--muted)", whiteSpace: "nowrap" }}>
            扩写进度 {bibleExpandedCount}/{bibleModuleEntries.length}
          </span>

          {bibleAllExpanded ? (
            <span style={{ fontSize: 11, color: "var(--good)" }}>全部模块已扩写</span>
          ) : (
            biblePendingModules.map((m) => (
              <span
                key={m.key}
                title={`${m.label}：${m.tone.label}`}
                style={{
                  fontSize: 11,
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  color: m.tone.color,
                  whiteSpace: "nowrap",
                }}
              >
                <i
                  style={{
                    width: 6,
                    height: 6,
                    borderRadius: "50%",
                    backgroundColor: m.tone.color,
                    display: "inline-block",
                  }}
                />
                {m.label}
                <span style={{ color: "var(--muted)" }}>{m.tone.label}</span>
              </span>
            ))
          )}

          {pendingBibleWaves.length > 0 && (
            <button
              className="ghost"
              onClick={() => retryBibleWaves(pendingBibleWaves)}
              disabled={saving}
              style={{ padding: "2px 10px", fontSize: 11, marginLeft: "auto" }}
              title="只重跑未完成的波次，已完成的模块不会被重抽"
            >
              {busy === "bible-expand"
                ? "正在补齐..."
                : `补齐未完成的 ${pendingBibleWaves.length} 路扩写`}
            </button>
          )}
        </div>

        {biblePipelineProblems.length > 0 && (
          <ul style={{ margin: 0, paddingLeft: 18, fontSize: 11, color: "var(--warn)" }}>
            {biblePipelineProblems.slice(0, 6).map((item, i) => (
              <li key={i}>{item}</li>
            ))}
          </ul>
        )}
      </div>
    ) : undefined;

  return (
    <div className="onboarding-page">
      <header className="onboarding-head">
        <button className="ghost" onClick={() => void handleExit()}>
          ← 书架
        </button>
        <div className="onboarding-head-title">
          <h2>新的立项</h2>
          <Badge tone="accent">
            {gateDone[6]
              ? "立项中 · 待建书"
              : gate === 4 || gate === 5
                ? "补充 · 故事圣经"
                : `立项中 · ${stepTitle(gate) ?? "小说设定"}`}
          </Badge>
        </div>
        <span className={`onboarding-save is-${saveState}`}>
          <i />
          {saveLabel}
        </span>
      </header>

      <div className="onboarding-body">
        <nav className="onboarding-rail">
          {RAIL_STEPS.map((s) => {
            const isCurrent = gate === s.gate;
            const isDone = Boolean(gateDone[s.gate]);
            const isReachable = canVisit(s.gate);
            const status = isDone
              ? "done"
              : isCurrent
                ? "current"
                : isReachable
                  ? "pending"
                  : "locked";

            const classNames = [
              "onboarding-step",
              isCurrent ? "is-current" : "",
              isDone ? "is-done" : "",
              !isReachable ? "is-unstarted" : "",
            ]
              .filter(Boolean)
              .join(" ");

            return (
              <button
                key={s.gate}
                className={classNames}
                onClick={() => visitStep(s.gate)}
                disabled={!isReachable}
                aria-current={isCurrent ? "step" : undefined}
                aria-label={`${s.title}：${stepStatusLabel(status)}`}
                title={
                  isDone
                    ? "已完成（点击回看，不会重新生成）"
                    : isCurrent
                      ? "执行中（点击停留在此步骤）"
                      : isReachable
                        ? "未开始（点击进入此步骤）"
                        : "未解锁（请先完成前面的步骤）"
                }
              >
                <StepStatusDot status={status} />
                <span className="onboarding-step-text">
                  <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <b>{s.title}</b>
                    {isCurrent && !isDone && (
                      <span className="onboarding-badge-progress">执行中</span>
                    )}
                  </span>
                  <em>{s.hint}</em>
                </span>
              </button>
            );
          })}

          {/* 补充入口：不在主线上，但不藏起来。主线跳过了圣经复核与扩写，
              作者想提前补细节时得有个地方点，否则只能等建书后去「故事圣经」页。 */}
          <div className="onboarding-rail-optional">
            <span className="onboarding-rail-optional-label">补充（可选）</span>
            {OPTIONAL_STEPS.map((s) => {
              const isCurrent = gate === s.gate;
              const isReachable = canVisit(s.gate);
              const done =
                s.gate === 4
                  ? Boolean(gateDone[4])
                  : bible && !bibleNeedsExpansion;
              const status = done
                ? "done"
                : isCurrent
                  ? "current"
                  : isReachable
                    ? "pending"
                    : "locked";
              return (
                <button
                  key={s.gate}
                  className={[
                    "onboarding-step",
                    "is-optional",
                    isCurrent ? "is-current" : "",
                    done ? "is-done" : "",
                    !isReachable ? "is-unstarted" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onClick={() => visitStep(s.gate)}
                  disabled={!isReachable}
                  aria-current={isCurrent ? "step" : undefined}
                  aria-label={`${s.title}：${stepStatusLabel(status)}`}
                  title={
                    s.gate === 4
                      ? "核对 t=0 在场人物、开局地点与初始状态（不挡流程）"
                      : "提前补齐规则、势力、谜题等扩写细节（不挡流程，建书后也能补）"
                  }
                >
                  <StepStatusDot status={status} size="small" />
                  <span className="onboarding-step-text">
                    <b>{s.title}</b>
                    <em>
                      {s.gate === 4
                        ? gateDone[4]
                          ? "已核对"
                          : "复核骨架与 t=0"
                        : bible && !bibleNeedsExpansion
                          ? "已扩写"
                          : "补齐细节（建议）"}
                    </em>
                  </span>
                </button>
              );
            })}
          </div>
          <p className="onboarding-rail-note">
            随时可以离开，进度会自己保存；回看不会重新生成。
          </p>
        </nav>

        <div className="onboarding-main">
          <div className="onboarding-content">
            <GateTitleBar
              icon={currentStep.icon}
              heading={currentStep.heading}
              desc={currentStep.desc}
              document={gateDocument}
            />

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

            {/* 终止是作者的选择，不是故障：用中性色，并明确告诉他可以重跑。 */}
            {cancelNotice && !error && (
              <Notice
                tone="warn"
                key={cancelNotice}
                icon="⏹"
                style={{ marginBottom: 16 }}
                onDismiss={() => setCancelNotice(null)}
              >
                {cancelNotice}
              </Notice>
            )}

            {loading && <Spinner label="读取立项进度…" />}

            {/* 小说设定 → 故事内核 */}
            {!loading && gate === 1 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div>
                  <label className="ob-field-label">📝 故事创意 / 核心脑洞</label>
                  <textarea
                    className="ob-textarea"
                    value={ideaText}
                    onChange={(e) => setIdeaText(e.target.value)}
                    rows={4}
                    placeholder="用几句话描述你想创作的故事。可以是一句话脑洞、一个特殊设定、一个人物、一种能力、一段关系、一个核心冲突，或者一个你认为特别有吸引力的剧情构想。（不需要提前设计完整世界观，也不需要把所有内容想清楚。AI会在保留原始创意的基础上帮助你完善故事。）"
                  />
                </div>

                <div>
                  <label className="ob-field-label" style={{ color: "var(--muted)", fontWeight: 400 }}>
                    创作约束（可选）
                  </label>
                  <textarea
                    className="ob-textarea"
                    value={constraints}
                    onChange={(e) => setConstraints(e.target.value)}
                    rows={2}
                    placeholder="例如：节奏要轻松搞笑，主角靠信息差/骚操作化解危机；不能写成苦大仇深或亲人病危倒计时。"
                  />
                  <div className="ob-field-hint">
                    写在这里的内容会被当作硬约束，AI 推断不得覆盖；留空表示未提供。
                  </div>
                </div>

                <div>
                  <label className="ob-field-label" style={{ color: "var(--muted)", fontWeight: 400 }}>
                    叙事基调（可多选）
                  </label>
                  <TagPicker
                    options={TONE_TAG_OPTIONS}
                    value={toneTags}
                    onChange={setToneTags}
                    emptyHint="未选则由 AI 根据创意自行判断——如果你想要轻松搞笑，建议勾上，否则模型很容易自作主张写成沉重悲情。"
                  />
                </div>

                <div>
                  <label className="ob-field-label" style={{ color: "var(--muted)", fontWeight: 400 }}>
                    明确避雷（可多选）
                  </label>
                  <TagPicker
                    options={AVOID_TAG_OPTIONS}
                    value={avoidTags}
                    onChange={setAvoidTags}
                    emptyHint="未选则按该类商业网文的常规毒点推演。"
                  />
                </div>

                <div className="ob-grid-2">
                  <div>
                    <label className="ob-field-label" style={{ color: "var(--muted)", fontWeight: 400 }}>
                      首发投放平台
                    </label>
                    <select
                      className="ob-select"
                      value={platformId}
                      onChange={(e) => handlePlatformChange(e.target.value)}
                    >
                      <option value="fanqie">
                        番茄小说（快节奏、黄金三章强钩子、脑洞/爽点直给、高情绪反馈）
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
                  <div>
                    <label className="ob-field-label" style={{ color: "var(--muted)", fontWeight: 400 }}>
                      核心题材（可选）
                    </label>
                    <select
                      className="ob-select"
                      value={genrePrimary}
                      onChange={(e) => setGenrePrimary(e.target.value)}
                    >
                      <option value="">由系统根据创意判断</option>
                      <option value="scifi">科幻 / 赛博朋克</option>
                      <option value="apocalypse">末世危机 / 安全屋囤货</option>
                      <option value="xianxia">传统仙侠 / 凡人流</option>
                      <option value="xuanhuan">东方玄幻 / 升级逆袭</option>
                      <option value="modern_city">都市异能 / 神豪职场</option>
                      <option value="suspense">悬疑克苏鲁 / 调查员</option>
                      <option value="time_loop">时间循环 / 智斗生死游戏</option>
                      <option value="infinite_flow">无限流 / 规则副本</option>
                      <option value="light_comedy">轻喜剧 / 反套路爽文</option>
                      <option value="romance">言情甜宠 / 情感拉扯</option>
                      <option value="revenge">复仇爽文 / 强强打脸</option>
                      <option value="history">历史架空 / 权谋争霸</option>
                      <option value="game">游戏竞技 / 全息网游</option>
                      <option value="hot_blooded">热血冒险 / 群像升级</option>
                      <option value="slice_of_life">日常种田 / 温馨经营</option>
                    </select>
                  </div>
                </div>

                {/* 创作控制配置（人称视角、体量、字数预算、开局偏好） */}
                <StageBlock
                  title="创作控制配置"
                  status="optional"
                  summary={`${POV_LABEL[povMode] ?? "第三人称有限视角"} · ${SCALE_LABEL[storyScale] ?? "长篇连载"} · 单章 ${chapterWordTarget} 字 · ${OPENING_LABEL[openingStyle] ?? "AI 智能推荐"}`}
                  open={showAdvConfig}
                  onToggle={() => setShowAdvConfig((v) => !v)}
                >
                  <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 12, lineHeight: 1.6 }}>
                    已根据所选平台智能预设，可自由微调。这些参数会作为硬约束喂给内核与后续所有节点。
                  </div>

                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "14px" }}>
                    {/* 人称视角 */}
                    <div>
                      <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "var(--muted)" }}>
                        人称视角（POV）：
                      </label>
                      <select
                        value={povMode}
                        onChange={(e) => setPovMode(e.target.value as POVMode)}
                        style={{
                          width: "100%",
                          backgroundColor: "var(--bg)",
                          border: "1px solid var(--line)",
                          borderRadius: "6px",
                          padding: "7px 10px",
                          color: "var(--text)",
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
                      <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "var(--muted)" }}>
                        开局切入偏好：
                      </label>
                      <select
                        value={openingStyle}
                        onChange={(e) => setOpeningStyle(e.target.value as OpeningStyle)}
                        style={{
                          width: "100%",
                          backgroundColor: "var(--bg)",
                          border: "1px solid var(--line)",
                          borderRadius: "6px",
                          padding: "7px 10px",
                          color: "var(--text)",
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
                      <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "var(--muted)" }}>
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
                          backgroundColor: "var(--bg)",
                          border: "1px solid var(--line)",
                          borderRadius: "6px",
                          padding: "7px 10px",
                          color: "var(--text)",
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
                        <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "var(--muted)" }}>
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
                            backgroundColor: "var(--bg)",
                            border: "1px solid var(--line)",
                            borderRadius: "6px",
                            padding: "7px 10px",
                            color: "var(--text)",
                            fontSize: "13px",
                          }}
                        />
                      </div>
                      <div style={{ flex: 1 }}>
                        <label style={{ display: "block", marginBottom: "6px", fontSize: "12px", color: "var(--muted)" }}>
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
                            backgroundColor: "var(--bg)",
                            border: "1px solid var(--line)",
                            borderRadius: "6px",
                            padding: "7px 10px",
                            color: "var(--text)",
                            fontSize: "13px",
                          }}
                        />
                      </div>
                    </div>
                  </div>
                </StageBlock>

                {kernel && (
                  <div
                    style={{
                      marginTop: 16,
                      padding: "12px 16px",
                      backgroundColor: "var(--panel)",
                      border: "1px solid var(--line)",
                      borderRadius: 6,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                    }}
                  >
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600, color: "var(--good)" }}>
                        ✓ 故事内核已生成（版本 v{kernelPointer?.working_version || 1}）
                      </div>
                      <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
                        小说设定已就绪。点击下方主按钮或右侧进入【故事内核】查看并微调 AI 推演出的内核全要素。
                      </div>
                    </div>
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => setGate(2)}
                      style={{ fontSize: 12, color: "var(--accent)", border: "1px solid rgba(201, 169, 107, 0.267)" }}
                    >
                      查看故事内核 →
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* 故事内核 (Story Kernel) */}
            {!loading && gate === 2 && (
              <div style={{ display: "grid", gap: 16 }}>
                {!kernel && (
                  <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                    <Empty>还没有故事内核。请点击下方按钮由 AI 基于「小说设定」推炼故事内核。</Empty>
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
                      <Notice
                        tone="bad"
                        key={kernelProblems.join("；")}
                        icon="⚠"
                        style={{ marginBottom: 14, fontSize: 12 }}
                      >
                        {kernelProblems.join("；")}
                      </Notice>
                    )}

                    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                      <div
                        id="audit-panel-kernel"
                        style={{
                          borderRadius: 10,
                          outline: `2px solid ${auditPulse === "kernel" ? "var(--bad)" : "transparent"}`,
                          outlineOffset: 3,
                          transition: "outline-color 0.2s ease",
                        }}
                      >
                        <DocumentAuditPanel
                          auditReport={kernelAudit}
                          onFixWarnings={handleFixKernelWarnings}
                          onFixConflicts={handleFixKernelConflicts}
                          isFixingWarnings={isFixingKernel}
                          isFixingConflicts={isFixingKernelConflicts}
                          fixResult={kernelFix}
                          data={kernel}
                        />
                      </div>
                      <KernelEditor
                        kernel={kernel}
                        onChange={setKernel}
                        projectId={draftId || undefined}
                        fieldSources={kernelEnvelope?.field_sources}
                        workingVersion={kernelPointer?.working_version || 1}
                        onRefreshEnvelope={refreshKernelEnvelope}
                      />
                    </div>

                    {gateDone[2] && (
                      <div style={{ fontSize: 11, color: "var(--good)", marginTop: 10 }}>
                        ✓ 内核已确认，后续步骤只读它；要改身份请开修订版本。
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* 故事圣经：骨架复核与扩写共用同一个工作区（两者都在左栏「补充」组里）。
                两步都不在主线上了（3B 已全量展示并自动确认），从左侧「补充」入口
                进来时按阶段换提示语。 */}
            {!loading && (gate === 4 || gate === 5) && (
              <div style={{ display: "grid", gap: 16 }}>
                {gate === 4 && (
                  <div
                    style={{
                      display: "flex",
                      alignItems: "baseline",
                      gap: 8,
                      padding: "0 2px",
                      fontSize: 12,
                      color: "var(--muted)",
                      lineHeight: 1.6,
                    }}
                  >
                    <span style={{ color: "var(--accent)", fontWeight: 600, whiteSpace: "nowrap" }}>
                      🦴 骨架版（扩写前）
                    </span>
                    <span>
                      这一版骨架是「开局设计」按你选的开局一次生成的：世界前提、t=0 在场的人物与开局地点。
                      规则、能力体系、势力、谜题与外貌声线留给扩写（那一步以初始状态为对齐基准）。
                      这一步是可选的：直接回「开局设计」点「下一步」也能进创作契约。
                    </span>
                  </div>
                )}

                {gate === 5 && (
                  <div
                    style={{
                      backgroundColor: "var(--panel)",
                      border: `1px solid ${bibleNeedsExpansion ? "rgba(201, 169, 107, 0.45)" : "var(--line)"}`,
                      borderRadius: 10,
                      padding: "12px 16px",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      flexWrap: "wrap",
                      gap: 12,
                    }}
                  >
                    <div style={{ fontSize: 12, color: "var(--text)", lineHeight: 1.6 }}>
                      {bibleNeedsExpansion ? (
                        <>
                          <strong style={{ color: "var(--accent)" }}>
                            🌍 补全版（初始状态已就绪）
                          </strong>
                          <div style={{ color: "var(--muted)" }}>
                            基于 Story Kernel 与「开局设计」选定的开局切入点、Genesis 初始状态并发扩写剩余细节，不覆盖你已改过的骨架。
                          </div>
                        </>
                      ) : (
                        <>
                          <strong style={{ color: "var(--good)" }}>✅ 故事圣经已补全</strong>
                          <div style={{ color: "var(--muted)" }}>
                            请审阅下方完整设定，确认无误后点击底部「确认完整圣经，进入创作契约」。
                          </div>
                        </>
                      )}
                    </div>
                    {bible && bibleNeedsExpansion && (
                      <button
                        className="primary"
                        onClick={() => retryBibleWaves(pendingBibleWaves)}
                        disabled={saving}
                        style={{ padding: "6px 16px", fontSize: 13 }}
                      >
                        {busy === "bible-expand"
                          ? "正在对齐初始状态扩写..."
                          : pendingBibleWaves.length > 0 && pendingBibleWaves.length < 4
                            ? `补齐剩余 ${pendingBibleWaves.length} 路扩写`
                            : "✨ 基于初始状态扩写圣经"}
                      </button>
                    )}
                  </div>
                )}

                {!bible && <Empty>还没有小说圣经草案。</Empty>}

                {bible && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                    <div
                      id="audit-panel-bible"
                      style={{
                        borderRadius: 10,
                        outline: `2px solid ${auditPulse === "bible" ? "var(--bad)" : "transparent"}`,
                        outlineOffset: 3,
                        transition: "outline-color 0.2s ease",
                      }}
                    >
                      <DocumentAuditPanel
                        auditReport={bibleAudit}
                        onFixWarnings={handleFixBibleWarnings}
                        onFixConflicts={handleFixBibleConflicts}
                        isFixingWarnings={isFixingBible}
                        isFixingConflicts={isFixingBibleConflicts}
                        fixResult={bibleFix}
                        data={bible}
                      />
                    </div>
                    <BibleCard
                      bible={bible}
                      projectId={draftId || undefined}
                      fieldSources={bibleEnvelope?.field_sources}
                      workingVersion={biblePointer?.working_version || 1}
                      isConfirmedDoc={bibleEnvelope?.lifecycle_status === "confirmed"}
                      onRefreshEnvelope={refreshBibleEnvelope}
                      phase={biblePhase}
                      statusExtra={bibleStatusStrip}
                    />
                  </div>
                )}
              </div>
            )}

            {/* 开局设计 —— 三个切入点 + 一句话输入，按「开始」生成整包 */}
            {!loading && gate === 3 && (
              <div style={{ display: "grid", gap: 16 }}>
                {genesisStaleReason && (
                  <Notice tone="warn" key={genesisStaleReason} icon="⚠️">
                    {genesisStaleReason}
                    <div style={{ marginTop: 4, opacity: 0.85 }}>
                      初始状态是照着一份旧的圣经推出来的，需要按当前骨架重新生成一次；确认后它才会重新生效。
                    </div>
                  </Notice>
                )}

                <StageBlock
                  title="开局切入点"
                  status={openingReady ? "done" : "active"}
                  summary={
                    chosenOpening ? (
                      <>
                        <Badge tone="good">{`切入点 ${chosenOpening.option_id}`}</Badge>
                        {chosenOpening.when && <span> · {chosenOpening.when}</span>}
                        {chosenOpening.preview && <span> · {chosenOpening.preview}</span>}
                      </>
                    ) : (
                      "三个节奏不同的开场；选中一个再按开始，也可以写一句自己的"
                    )
                  }
                  open={!openingReady}
                  onToggle={() => undefined}
                  actions={
                    chosenOpening ? (
                      // 已完成时 3A 是收起的，正文里的「换一个」根本点不到：
                      // 改选入口只能放在标题栏。
                      <button
                        className="ghost"
                        onClick={unlockOpening}
                        disabled={saving || Boolean(busy)}
                        title="重新选一个出发点（会按新开局重新生成圣经与初始状态）"
                      >
                        换一个切入点
                      </button>
                    ) : openingProposal ? (
                      <button
                        className="ghost"
                        onClick={regenerateOpenings}
                        disabled={saving || Boolean(busy)}
                        title="换一批新的切入点"
                      >
                        {busy === "opening" ? "换一批中…" : "🔄 换一批"}
                      </button>
                    ) : undefined
                  }
                >
                  {chosenOpening ? (
                    <OpeningConditionsCard
                      proposal={openingProposal ?? { variation_axis: "manual", options: [chosenOpening] }}
                      chosenId={chosenOpening.option_id}
                      onUnlock={unlockOpening}
                      busy={saving || Boolean(busy)}
                    />
                  ) : openingProposal ? (
                    <OpeningConditionsCard
                      proposal={openingProposal}
                      problems={openingProblems}
                      selectedId={openingPick}
                      onSelect={(option) => setOpeningPick(option.option_id)}
                      busy={saving || Boolean(busy)}
                    />
                  ) : (
                    <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                      <div className="ob-empty-hint">
                        还没有开局切入点。系统会按已确认的内核设计三个节奏完全不同的切入方式。
                      </div>
                      {!busy && (
                        <button
                          className="primary"
                          onClick={() => proposeOpening()}
                          disabled={saving}
                          style={{ padding: "6px 18px", fontSize: 13 }}
                        >
                          🚀 设计开局切入点
                        </button>
                      )}
                    </div>
                  )}

                  {!chosenOpening && !openingReady && (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        startOpening();
                      }}
                      style={{ marginTop: 12, display: "flex", gap: 8, flexWrap: "wrap" }}
                    >
                      <input
                        className="ob-compose-input"
                        value={manualOpening}
                        onChange={(e) => {
                          setManualOpening(e.target.value);
                          // 开始写自己的切入点 = 放弃候选项：三个框一律回到未选中，
                          // 否则界面会同时显示「选了 B」和「写了自定义」，按钮该听谁的说不清。
                          setOpeningPick(null);
                        }}
                        onFocus={() => {
                          // 光标一进输入框就当作改走手写：三个候选卡同时取消选中，
                          // 不用先打字才生效（空输入框也算表了态）。
                          setOpeningPick(null);
                        }}
                        placeholder="输入你自己想要的开局切入点"
                        disabled={saving || Boolean(busy)}
                        style={{ flex: 1, minWidth: 0 }}
                      />
                      <button
                        className="primary"
                        type="submit"
                        disabled={saving || busy !== null || !startReady}
                        style={{ flex: "none", padding: "6px 16px", fontSize: 13 }}
                      >
                        {busy === "opening-pack" ? "生成中…" : startLabel}
                      </button>
                    </form>
                  )}
                </StageBlock>

                <StageBlock
                  title="开局舞台"
                  status={openingReady ? "done" : chosenOpening ? "active" : "locked"}
                  summary={
                    busy === "opening-pack" && openingReady
                      ? "正在按当前切入点重跑这一包：圣经骨架与 t=0 初始状态会整体替换"
                      : openingReady
                        ? "已按切入点铺开舞台：故事圣经骨架与 t=0 初始状态已就绪，可以进入下一步"
                        : chosenOpening
                          ? "开场舞台正在铺开：一次生成故事圣经骨架与那一刻的世界状态"
                          : "先在上方选定切入点，系统再铺开这片舞台"
                  }
                  open
                  onToggle={() => undefined}
                  actions={
                    // 重新生成摆在这里而不是标题栏：被覆盖的两份数据就摊在下面，
                    // 作者点之前能看见自己会失去什么。
                    openingReady ? (
                      <button
                        className="ghost"
                        onClick={regenerateOpeningStage}
                        disabled={saving || Boolean(busy)}
                        title="按当前切入点重跑这一包：圣经骨架与 t=0 初始状态都会重新生成，覆盖当前工作草稿"
                      >
                        {busy === "opening-pack" ? "重新生成中…" : "🔄 重新生成"}
                      </button>
                    ) : undefined
                  }
                >
                  {openingReady ? (
                    <div style={{ display: "grid", gap: 12 }}>
                      {busy === "opening-pack" && (
                        <div style={{ color: "var(--muted)", fontSize: 12, lineHeight: 1.7 }}>
                          正在按当前切入点重跑这一包：旧结果先留在下面，生成完成后整体替换。
                        </div>
                      )}
                      <div style={{ display: "grid", gap: 4 }}>
                        <div style={{ fontSize: 13, lineHeight: 1.7 }}>
                          <span style={{ color: "var(--muted)" }}>主角：</span>
                          {openingProtagonist?.name ?? "（Bible 里待定）"}
                          {openingProtagonist?.role ? (
                            <span style={{ color: "var(--muted)" }}> · {openingProtagonist.role}</span>
                          ) : null}
                        </div>
                        {(() => {
                          const where = (
                            genesis as {
                              state?: { starting_location?: { name?: string; environment?: string } };
                            } | null
                          )?.state?.starting_location;
                          if (!where?.name) return null;
                          return (
                            <div style={{ fontSize: 13, lineHeight: 1.7 }}>
                              <span style={{ color: "var(--muted)" }}>第一幕：</span>
                              {where.name}
                              {where.environment ? (
                                <span style={{ color: "var(--muted)" }}> · {where.environment}</span>
                              ) : null}
                            </div>
                          );
                        })()}
                      </div>
                      {/* 生成结果直接铺在这里：圣经骨架与初始状态各回各家
                          （`bibles` / `projects.genesis`），建书后在「故事圣经」
                          与「实时状态」两个主页看同一份数据，不另存副本。 */}
                      <div style={{ color: "var(--muted)", fontSize: 12, lineHeight: 1.7 }}>
                        下面是刚生成的两份数据：圣经骨架会进「故事圣经」，t=0 初始状态会进
                        「实时状态」，建书后在各自主页看。这一步的骨架只写开局那一刻真正需要的
                        那一块——规则、能力体系、势力与谜题留到「圣经扩写」补。
                      </div>
                      {/* 审计面板必须挂在开局设计这一步：标题栏的审计按钮在这一步同样可用
                          （gateDocument 含 gate===3），只挂第 4/5 步时点完按钮结果
                          存在本地状态里、页面上却看不见。面板无报告时自渲染为 null。 */}
                      <div
                        id="audit-panel-bible"
                        style={{
                          borderRadius: 10,
                          outline: `2px solid ${auditPulse === "bible" ? "var(--bad)" : "transparent"}`,
                          outlineOffset: 3,
                          transition: "outline-color 0.2s ease",
                        }}
                      >
                        <DocumentAuditPanel
                          auditReport={bibleAudit}
                          onFixWarnings={handleFixBibleWarnings}
                          onFixConflicts={handleFixBibleConflicts}
                          isFixingWarnings={isFixingBible}
                          isFixingConflicts={isFixingBibleConflicts}
                          fixResult={bibleFix}
                          data={bible}
                        />
                      </div>
                      <BibleCard
                        bible={bible as NovelBibleV0}
                        projectId={draftId || undefined}
                        fieldSources={bibleEnvelope?.field_sources}
                        workingVersion={biblePointer?.working_version || 1}
                        isConfirmedDoc={bibleEnvelope?.lifecycle_status === "confirmed"}
                        onRefreshEnvelope={refreshBibleEnvelope}
                        phase={biblePhase}
                      />
                      {genesis && (
                        <GenesisCard
                          document={genesis}
                          problems={genesisProblems}
                          characters={bible?.characters || []}
                        />
                      )}
                    </div>
                  ) : busy === "opening-pack" ? (
                    <div style={{ color: "var(--muted)", fontSize: 12, lineHeight: 1.7 }}>
                      按切入点「{chosenOpening?.when || chosenOpening?.preview || ""}」铺开舞台：
                      正在一次生成故事圣经骨架与 t=0 初始状态，请稍候。
                    </div>
                  ) : (
                    <div style={{ color: "var(--muted)", fontSize: 12, opacity: 0.6 }}>
                      等待选定切入点。
                    </div>
                  )}
                  {openingProblems.length > 0 && (
                    <ul style={{ color: "var(--warn)", fontSize: 12, paddingLeft: 18, margin: "8px 0 0" }}>
                      {openingProblems.map((p, i) => (
                        <li key={`op-${i}`}>{p.issue}</li>
                      ))}
                    </ul>
                  )}
                </StageBlock>
              </div>
            )}

            {/* 故事圣经骨架（开局设计生成的结果）与生成/复核初始状态（Genesis） */}
            {!loading && gate === 4 && (
              <div>
                {genesisStaleReason && (
                  <Notice tone="warn" key={genesisStaleReason} icon="⚠️">
                    {genesisStaleReason}
                    <div style={{ marginTop: 4, opacity: 0.85 }}>
                      初始状态是照着一份旧的圣经推出来的，需要按当前骨架重新生成一遍；确认后它才会重新生效。
                    </div>
                  </Notice>
                )}
                <StageNav
                  items={[
                    { key: "opening", label: "故事圣经骨架", done: Boolean(bible) },
                    { key: "genesis", label: "初始世界状态", done: gateDone[4], locked: !bible },
                  ]}
                  value={stage4}
                  onChange={setStage4Pick}
                />

                <StageBlock
                  title="故事圣经骨架"
                  status={bible ? "done" : "locked"}
                  summary={
                    bible
                      ? `已按开局「${chosenOpening?.when || chosenOpening?.preview || "开局"}」生成骨架；要调整请在下方故事圣经编辑`
                      : "需要先在开局设计里选定切入点并生成故事圣经"
                  }
                  open={stage4 === "opening"}
                  onToggle={() => setStage4Pick("opening")}
                >
                  {!bible && (
                    <div className="ob-empty-hint">
                      还没有故事圣经。回到「开局设计」选定一个切入点，系统会一次生成圣经骨架与初始状态。
                    </div>
                  )}
                  {bible && (
                    <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
                      圣经由「开局设计」的开局卡立起：主角名、在场配角、开局地点都在骨架里。要调整请直接在
                      「故事圣经」这一步编辑；初始状态若与之冲突，下方会提示重新生成。
                    </div>
                  )}
                </StageBlock>

                <StageBlock
                  title="初始世界基线 Genesis v2.0"
                  status={gateDone[4] ? "done" : bible ? "active" : "locked"}
                  summary={
                    genesis
                      ? "t=0 客观世界状态已生成，确认后冻结为唯一真相源"
                      : bible
                        ? "开局已选定，可以生成 t=0 的世界状态"
                        : "需先在上方生成故事圣经"
                  }
                  open={stage4 === "genesis"}
                  onToggle={() => setStage4Pick("genesis")}
                >
                  {!genesis && (
                    <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                      <div className="ob-empty-hint">
                        {bible
                          ? "开局已选定。点击下方按钮生成 t=0 客观世界状态（只写开局卡上写明的事实，卡外一律视为未发生）。"
                          : "请先在上方生成故事圣经。"}
                      </div>
                      {bible && (
                        <button
                          className="primary"
                          onClick={generateGenesis}
                          disabled={saving}
                          style={{ padding: "8px 24px", fontSize: 14 }}
                        >
                          {busy === "genesis" ? "正在实例化初始世界基线..." : "⚡ 实例化初始世界基线"}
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
                    <div className="ob-actions">
                      <button
                        className="ghost"
                        onClick={generateGenesis}
                        disabled={saving || !chosenOpening}
                        title={chosenOpening ? "" : "先在开局设计里选定切入点"}
                        style={{ padding: "4px 12px", fontSize: 12 }}
                      >
                        {busy === "genesis" ? "重新推导中..." : "重新生成草案"}
                      </button>
                      <span className="ob-note">
                        Genesis 确认后即冻结；之后所有状态都是「它 + 已提交的 Delta」。
                      </span>
                    </div>
                  )}
                </StageBlock>
              </div>
            )}

            {/* 创作契约 (Baseline Contract) */}
            {!loading && gate === 6 && (
              <div style={{ display: "grid", gap: 16 }}>
                <div
                  style={{
                    backgroundColor: "var(--panel-2)",
                    border: "1px solid var(--line)",
                    borderRadius: 8,
                    padding: "12px 16px",
                  }}
                >
                  <div
                    style={{
                      fontSize: 14,
                      fontWeight: 600,
                      color: "var(--accent)",
                      marginBottom: 4,
                    }}
                  >
                    ⚖️ 基础创作契约（Baseline Contract）
                  </div>
                  <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.6 }}>
                    确定性代码自动编译 Genesis 与 Bible 中的时间线禁区、剧透锁与规则天花板；LLM 提炼角色防 OOC 语言指纹与全书文风护栏。作为后续叙事架构与细纲规划的硬边界。
                  </div>
                </div>

                {!baselineContract && (
                  <div
                    style={{
                      border: "1px dashed var(--line)",
                      borderRadius: 8,
                      padding: "24px 16px",
                      textAlign: "center",
                    }}
                  >
                    <div style={{ fontSize: 13, color: "var(--text)", marginBottom: 6 }}>
                      尚未编译基础创作契约
                    </div>
                    <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 12 }}>
                      契约只写后续创作必须遵守的规则：从内核、开局状态与圣经里提炼依据，分成八类，并标注每条规则的等级与改动权限。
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
                    onConfirm={gateDone[6] ? undefined : confirmBaselineContract}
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
                    <span style={{ fontSize: 11, color: "var(--muted)", lineHeight: 1.7 }}>
                      确认后进入「规划与建书」（叙事架构与细纲）。后续规划中若引入新实体，将触发增量 Bible 同步与契约升级。
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* 规划与建书 */}
            {/* 规划与建书：战略架构 → 第一章局面卡 → 卷结构 → 建书 */}
            {!loading && gate === 7 && (
              <div>
                <StageNav
                  items={[
                    { key: "architecture", label: "战略架构", done: archConfirmed },
                    { key: "volume", label: "卷结构", done: Boolean(volumePlan), locked: !plan },
                    { key: "build", label: "建书入库", done: gateDone[7], locked: !plan },
                  ]}
                  value={stage6}
                  onChange={setStage6Pick}
                />

                {/* 战略架构：生成 → 审阅 → 确认 → 规划三章 */}
                <StageBlock
                  title="战略架构（因果链 · 剧情弧 · 伏笔）"
                  status={archConfirmed ? "done" : "active"}
                  summary={
                    architecture
                      ? archConfirmed
                        ? "已确认：第一章的局面必须服从这份战略，不得另起主线"
                        : "草案已生成，逐项核对后确认才能规划章节"
                      : "尚未生成：类型杠杆、当前这一幕的局面、伏笔账本与压力时钟都在这一步定下来"
                  }
                  actions={
                    architecture ? (
                      <button
                        className="ghost"
                        onClick={regenerateArchitecture}
                        disabled={saving}
                        style={{ padding: "4px 12px", fontSize: 12 }}
                        title={
                          archConfirmed
                            ? "解锁已确认架构并重新生成；第一章局面卡与卷结构草稿会作废"
                            : "覆盖当前草案，重新推演全书结构"
                        }
                      >
                        {busy === "architecture"
                          ? "重新生成中..."
                          : archConfirmed
                            ? "解锁并重新生成"
                            : "重新生成"}
                      </button>
                    ) : undefined
                  }
                  open={stage6 === "architecture"}
                  onToggle={() => setStage6Pick("architecture")}
                >
                  {!architecture && (
                    <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                      <div className="ob-empty-hint">
                        依据已确认的内核、圣经、初始状态与创作契约，推演这本书的类型杠杆（规则外的另一种读法）、
                        当前这一幕要打通的局面与退出条件、线间耦合、伏笔账本与世界压力时钟。只给局面，不给解法。
                      </div>
                      <button
                        className="primary"
                        onClick={generateArchitecture}
                        disabled={saving}
                        style={{ padding: "8px 24px", fontSize: 14 }}
                      >
                        {busy === "architecture" ? "正在设计叙事架构..." : "🧭 生成全书战略架构"}
                      </button>
                    </div>
                  )}

                  {architecture && (
                    <ArchitectureCard
                      document={architecture}
                      problems={architectureProblems}
                      characters={bible?.characters || []}
                      onConfirm={archConfirmed ? undefined : confirmArchitecture}
                      busy={busy === "confirm-architecture"}
                      embedded
                      // 与成书后的「叙事架构」页是同一份文档：这里默认只摊摘要，
                      // 全量条目折在「展开完整架构」后面，避免同一张长卡出现两次。
                      collapsible
                    />
                  )}

                  {architecture && !archConfirmed && (
                    <div className="ob-actions">
                      <span className="ob-note">
                        确认后才能排第一章的局面：它不能另起主线，也不能替你决定解法。
                        确认后若想大改，可用阶段标题右侧的「解锁并重新生成」。
                      </span>
                    </div>
                  )}
                </StageBlock>

                {/* 6B 第一章局面卡：建书只排当前章 */}
                <StageBlock
                  title="第一章局面卡"
                  status={plan ? "done" : archConfirmed ? "active" : "locked"}
                  summary={
                    plan
                      ? `已排好第一章：${plan.chapters.length} 张局面卡（戏剧靶心 + 无序舞台要素 + 章末落脚点）`
                      : archConfirmed
                        ? "只排即将开写的这一章；第 2 章起在导演台里，按上一章实际发生的事现场排"
                        : "需先确认战略架构"
                  }
                  open={stage6 === "opening"}
                  onToggle={() => setStage6Pick("opening")}
                >
                  {!plan && !archConfirmed && (
                    <div className="ob-empty-hint">
                      🔒 请先确认全书战略架构，确认锁定后才能排第一章的局面。
                    </div>
                  )}

                  {!plan && archConfirmed && (
                    <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                      <div className="ob-empty-hint">
                        不再预写三章剧本：只排**即将开写的这一章**——戏剧靶心、摆在桌上可撞上的要素（出口 / 契机 /
                        压迫 / 筹码，无先后顺序）、必须发生的几条，以及断在高张力瞬间的章末落脚点。
                        本章定稿入库后，系统再按正文里真实发生的事排第 2 章，你的选择才算数。
                      </div>
                      <button
                        className="primary"
                        onClick={generatePlan}
                        disabled={saving}
                        style={{ padding: "8px 24px", fontSize: 13 }}
                      >
                        {busy === "plan" ? "正在排第一章局面卡…" : "✨ 生成第一章局面卡"}
                      </button>
                      {planError && (
                        <div className="ob-error" style={{ width: "100%" }}>
                          <div style={{ fontWeight: 600, marginBottom: 4 }}>
                            规划失败（本次模型调用可能已经完成，但被契约闸门拦下了）
                          </div>
                          {planError}
                        </div>
                      )}
                    </div>
                  )}

                  {plan && (
                    <div>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "flex-start",
                          justifyContent: "space-between",
                          gap: 12,
                          flexWrap: "wrap",
                          marginBottom: 12,
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontSize: 14, fontWeight: 600, color: "var(--text)", marginBottom: 4 }}>
                            📖 {plan.volume_title}
                          </div>
                          <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
                            <strong>这一章要打通的局面：</strong>
                            {plan.volume_goal}
                          </div>
                          <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
                            第 2 章起不在这里预排：本章定稿后，导演台会按实际发生的事现场排出下一章。
                          </div>
                        </div>
                        <button
                          className="ghost"
                          onClick={generatePlan}
                          disabled={saving}
                          style={{ padding: "4px 12px", fontSize: 12 }}
                        >
                          {busy === "plan" ? "重新排中…" : "重新排第一章局面卡"}
                        </button>
                      </div>

                      {planError && (
                        <div className="ob-error">
                          <div style={{ fontWeight: 600, marginBottom: 4 }}>上一次规划被拦下</div>
                          {planError}
                        </div>
                      )}

                      {/* 降级交付提示：局面卡能用，但压力包/开篇契约有已知缺陷。
                          后端不再 422 了，缺陷就得在这里让作者看见——
                          降级可以，静默不行。 */}
                      {!planWarningsDismissed && (plan.warnings?.length ?? 0) > 0 && (
                        <div className="ob-warn">
                          <div className="ob-warn-head">
                            <span>
                              ⚠️ 局面卡已交付，但有 {plan.warnings!.length} 处不达标（不影响继续往下走）
                            </span>
                            <button
                              className="ghost ob-warn-dismiss"
                              onClick={() => setPlanWarningsDismissed(true)}
                            >
                              知道了
                            </button>
                          </div>
                          <ul className="ob-warn-list">
                            {plan.warnings!.map((w, i) => (
                              <li key={i}>{w}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {plan.chapters.map((ch: any) => {
                        const isOpen = openChapters.includes(ch.chapter_no);
                        return (
                          <div
                            key={ch.chapter_no}
                            className={`chapter-row${isOpen ? " is-open" : ""}`}
                          >
                            <div
                              className="chapter-row-head"
                              role="button"
                              tabIndex={0}
                              onClick={() => toggleChapter(ch.chapter_no)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  e.preventDefault();
                                  toggleChapter(ch.chapter_no);
                                }
                              }}
                            >
                              <span className="chapter-row-no">
                                CH{String(ch.chapter_no).padStart(2, "0")}
                              </span>
                              <span className="chapter-row-title">
                                {ch.working_title || ch.title}
                              </span>
                              <span className="chapter-row-meta">
                                <span>
                                  {ch.word_window
                                    ? `${ch.word_window.min}~${ch.word_window.max} 字`
                                    : "按篇幅档位"}
                                </span>
                                <span>{ch.estimated_turns ? `约 ${ch.estimated_turns} 场` : "动态场次"}</span>
                                <span>
                                  {Array.isArray(ch.scene_affordances)
                                    ? `${ch.scene_affordances.length} 个要素`
                                    : "无要素"}
                                </span>
                                {ch.chapter_no === 1 && <Badge tone="accent">立即开篇</Badge>}
                              </span>
                              <span className="stage-caret">{isOpen ? "▾" : "▸"}</span>
                            </div>

                            {isOpen && (
                              <div className="chapter-row-body">
                                <div>
                                  <strong>🎯 戏剧靶心：</strong>
                                  {ch.chapter_goal || ch.goal_text}
                                </div>
                                {ch.entry_premise && (
                                  <div>
                                    <strong>🏁 承接处境：</strong>
                                    {ch.entry_premise}
                                  </div>
                                )}
                                <div>
                                  <strong>⚡ 局势对抗与时钟压力：</strong>
                                  {ch.active_conflict_and_pressure || ch.conflict}
                                </div>

                                {Array.isArray(ch.scene_affordances) && ch.scene_affordances.length > 0 && (
                                  <>
                                    <h5>🎲 舞台要素（没有先后顺序，先碰哪张都行）</h5>
                                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                                      {ch.scene_affordances.map((af: any, aIdx: number) => (
                                        <div
                                          key={af.affordance_id || aIdx}
                                          style={{
                                            padding: "6px 10px",
                                            borderRadius: 5,
                                            borderLeft: "2px solid var(--accent)",
                                            background: "var(--panel-2)",
                                            fontSize: 12,
                                          }}
                                        >
                                          <div>
                                            <strong>{AFFORDANCE_LABEL[af.kind] ?? "要素"}：</strong>
                                            {af.label}
                                          </div>
                                          {af.detail && (
                                            <div style={{ color: "var(--muted)", marginTop: 2 }}>{af.detail}</div>
                                          )}
                                          {af.trigger && (
                                            <div style={{ color: "var(--warn)", marginTop: 2 }}>
                                              🔍 触发条件：{af.trigger}
                                            </div>
                                          )}
                                        </div>
                                      ))}
                                    </div>
                                  </>
                                )}

                                {Array.isArray(ch.waypoints) && ch.waypoints.length > 0 && (
                                  <>
                                    <h5>📌 必须发生（不写就不成立，同样没有先后）</h5>
                                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                                      {ch.waypoints.map((wp: any, wIdx: number) => (
                                        <div
                                          key={wp.waypoint_id || wIdx}
                                          style={{
                                            padding: "6px 10px",
                                            borderRadius: 5,
                                            borderLeft: "2px solid var(--good)",
                                            background: "var(--panel-2)",
                                            fontSize: 12,
                                          }}
                                        >
                                          <div>{typeof wp === "string" ? wp : wp.objective}</div>
                                          {typeof wp === "object" && wp.tone_checkpoint && (
                                            <div style={{ color: "var(--warn)", marginTop: 2 }}>
                                              🎭 调剂提示：{wp.tone_checkpoint}
                                            </div>
                                          )}
                                          {typeof wp === "object" && wp.unlocks_timeline_guard && (
                                            <div style={{ color: "var(--good)", marginTop: 2 }}>
                                              🔓 触发解锁时间线禁区：{wp.unlocks_timeline_guard}
                                            </div>
                                          )}
                                        </div>
                                      ))}
                                    </div>
                                  </>
                                )}

                                {ch.director_freedom_space && (
                                  <>
                                    <h5>💡 留给你发挥的空间</h5>
                                    <div style={{ color: "var(--muted)" }}>{ch.director_freedom_space}</div>
                                  </>
                                )}

                                <h5>🪝 章末落脚点</h5>
                                <div style={{ color: "var(--accent)" }}>
                                  {typeof ch.exit_hook === "object" && ch.exit_hook?.hook_target
                                    ? `[${ch.exit_hook.hook_type}] ${ch.exit_hook.hook_target}`
                                    : ch.hook_text}
                                </div>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </StageBlock>

                {/* 6C 卷结构与第一卷章节骨架 */}
                <StageBlock
                  title="卷结构与第一卷章节骨架"
                  status={
                    volumePlan ? "done" : plan ? "active" : "locked"
                  }
                  summary={
                    volumePlan
                      ? `全书 ${volumePlan.volumes.length} 卷 · ${volumePlan.volumes
                          .map((v) => v.title)
                          .join(" / ")}${
                          volumePlan.volume_one_chapters.length
                            ? ` · 第一卷已排 ${volumePlan.volume_one_chapters.length} 章骨架`
                            : ""
                        }`
                      : plan
                        ? "定下全书分几卷、每卷目标，以及第一卷还没细纲的章怎么排"
                        : "需先生成第一章局面卡"
                  }
                  open={stage6 === "volume"}
                  onToggle={() => setStage6Pick("volume")}
                >
                  {!plan && (
                    <div className="ob-empty-hint">
                      🔒 先生成第一章局面卡：骨架要从「第一个没有细纲的章」往后排，
                      否则会和这一章打架。
                    </div>
                  )}

                  {plan && !volumePlan && (
                    <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
                      <div className="ob-empty-hint">
                        架构回答了「全书往哪走」，细纲回答了「前三章怎么写」，
                        中间还缺一层：全书分几卷、每卷要干什么、第一卷剩下的章怎么排。
                        这一层只给方向和阻力，不写场景与台词——具体怎么演仍然是导演台的事。
                      </div>
                      <button
                        className="primary"
                        onClick={generateVolumePlan}
                        disabled={saving || !archConfirmed}
                        title={archConfirmed ? "" : "先确认叙事架构"}
                        style={{ padding: "8px 24px", fontSize: 13 }}
                      >
                        {busy === "volume-plan" ? "正在规划卷结构..." : "📚 生成卷结构与章节骨架"}
                      </button>
                      {volumePlanError && (
                        <div className="ob-error" style={{ width: "100%" }}>
                          <div style={{ fontWeight: 600, marginBottom: 4 }}>卷结构规划失败</div>
                          {volumePlanError}
                        </div>
                      )}
                    </div>
                  )}

                  {volumePlan && (
                    <div>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 12,
                          flexWrap: "wrap",
                          marginBottom: 12,
                        }}
                      >
                        <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
                          共 <b style={{ color: "var(--text)" }}>{volumePlan.volumes.length}</b> 卷
                          {volumePlan.volume_one_chapters.length > 0 && (
                            <>
                              ，第一卷已排到第{" "}
                              <b style={{ color: "var(--text)" }}>
                                {volumePlan.volume_one_chapters[
                                  volumePlan.volume_one_chapters.length - 1
                                ].chapter_no}{" "}
                                章
                              </b>
                            </>
                          )}
                        </div>
                        <button
                          className="ghost"
                          onClick={generateVolumePlan}
                          disabled={saving}
                          style={{ padding: "4px 12px", fontSize: 12 }}
                        >
                          {busy === "volume-plan" ? "重新规划中..." : "重新规划卷结构"}
                        </button>
                      </div>

                      {volumePlanError && (
                        <div className="ob-error">
                          <div style={{ fontWeight: 600, marginBottom: 4 }}>上一次规划被拦下</div>
                          {volumePlanError}
                        </div>
                      )}

                      {volumePlan.volumes.map((vol) => (
                        <div
                          key={vol.volume_no}
                          style={{
                            border: "1px solid var(--line-soft)",
                            borderRadius: 8,
                            background: "var(--bg-soft)",
                            padding: "10px 14px",
                            marginBottom: 8,
                          }}
                        >
                          <div
                            style={{
                              display: "flex",
                              alignItems: "baseline",
                              gap: 8,
                              flexWrap: "wrap",
                              marginBottom: 4,
                            }}
                          >
                            <span
                              style={{
                                fontFamily: "var(--mono)",
                                fontSize: 11,
                                color: "var(--accent)",
                              }}
                            >
                              VOL{String(vol.volume_no).padStart(2, "0")}
                            </span>
                            <b style={{ fontSize: 13, color: "var(--text)" }}>{vol.title}</b>
                            {vol.chapter_range && (
                              <span style={{ fontSize: 11, color: "var(--muted)" }}>
                                第 {vol.chapter_range} 章
                              </span>
                            )}
                            <span style={{ fontSize: 11, color: "var(--muted)" }}>
                              {vol.arc_ids.length} 个单元
                            </span>
                          </div>
                          <div style={{ fontSize: 12, lineHeight: 1.75, color: "var(--text)" }}>
                            <div>
                              <span style={{ color: "var(--muted)" }}>目标：</span>
                              {vol.goal}
                            </div>
                            <div>
                              <span style={{ color: "var(--muted)" }}>核心冲突：</span>
                              {vol.central_conflict}
                            </div>
                            {vol.exit_state && (
                              <div>
                                <span style={{ color: "var(--muted)" }}>收束状态：</span>
                                <span style={{ color: "var(--accent)" }}>{vol.exit_state}</span>
                              </div>
                            )}
                          </div>
                        </div>
                      ))}

                      {volumePlan.volume_one_chapters.length > 0 && (
                        <>
                          <h5
                            style={{
                              margin: "14px 0 6px",
                              fontSize: 12,
                              color: "var(--accent)",
                            }}
                          >
                            第一卷章节骨架（只给目标与阻力，场景由导演台定）
                          </h5>
                          {volumePlan.volume_one_chapters.map((ch) => (
                            <div
                              key={ch.chapter_no}
                              style={{
                                display: "flex",
                                gap: 10,
                                alignItems: "baseline",
                                padding: "6px 10px",
                                borderRadius: 5,
                                borderLeft: "2px solid var(--line)",
                                background: "var(--panel-2)",
                                marginBottom: 4,
                                fontSize: 12,
                              }}
                            >
                              <span
                                style={{
                                  fontFamily: "var(--mono)",
                                  fontSize: 11,
                                  color: "var(--muted)",
                                  flex: "none",
                                }}
                              >
                                CH{String(ch.chapter_no).padStart(2, "0")}
                              </span>
                              <span style={{ flex: "none", color: "var(--text)" }}>
                                {ch.title}
                              </span>
                              <span style={{ color: "var(--muted)", lineHeight: 1.7 }}>
                                {ch.goal}
                                {ch.conflict ? `｜阻力：${ch.conflict}` : ""}
                              </span>
                            </div>
                          ))}
                        </>
                      )}

                      {volumePlan.notes && (
                        <div
                          style={{
                            marginTop: 10,
                            fontSize: 11,
                            lineHeight: 1.7,
                            color: "var(--muted)",
                          }}
                        >
                          💡 {volumePlan.notes}
                        </div>
                      )}
                    </div>
                  )}
                </StageBlock>

                {/* 建书入库 */}
                <StageBlock
                  title="建书入库"
                  // `gateDone[6]` 是「创作契约已确认」，建书前就已经是 true；
                  // 建书完成记在 `gateDone[7]`。用错索引会让这一块在还没建书时
                  // 就显示「已完成」，作者以为书已经进书架了。
                  status={plan ? (gateDone[7] ? "done" : "active") : "locked"}
                  summary={
                    plan
                      ? volumePlan
                        ? `前置条件齐备：内核 / 圣经 / 初始状态 / 契约 / 架构 / 第一章局面卡 / ${volumePlan.volumes.length} 卷目标，将在一个事务里落库`
                        : "前置条件齐备（未做卷结构，将按「一卷」写入 goals）"
                      : "需先生成第一章局面卡"
                  }
                  open={stage6 === "build"}
                  onToggle={() => setStage6Pick("build")}
                >
                  {biblePatch && (
                    <div
                      style={{
                        background: "var(--bg-soft)",
                        border: "1px solid var(--line-soft)",
                        borderRadius: 8,
                        padding: "12px 14px",
                        marginBottom: 12,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                        <span style={{ fontSize: 13, fontWeight: 600, color: "var(--text)" }}>
                          🔄 Bible 受控增量同步
                        </span>
                        <Badge tone="good">已自动合并</Badge>
                      </div>
                      <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 10, lineHeight: 1.6 }}>
                        规划引入了新实体，已自动补录入圣经并生成对应的人物护栏与规则。
                      </div>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, fontSize: 12 }}>
                        <span>👤 新增人物 <b>{biblePatch.new_characters?.length ?? 0}</b></span>
                        <span>🏰 新增势力 <b>{biblePatch.new_factions?.length ?? 0}</b></span>
                        <span>📍 新增地点 <b>{biblePatch.new_locations?.length ?? 0}</b></span>
                        <span>🗡️ 新增道具 <b>{biblePatch.new_key_items?.length ?? 0}</b></span>
                      </div>
                    </div>
                  )}

                  {plan ? (
                    <div
                      style={{
                        border: "1px solid rgba(116, 191, 156, 0.35)",
                        background: "var(--good-soft)",
                        borderRadius: 8,
                        padding: "14px 16px",
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                        <span style={{ fontSize: 14, fontWeight: 600, color: "var(--good)" }}>
                          🚀 规划就绪，准备建书
                        </span>
                        <Badge tone="good">前置齐备</Badge>
                      </div>
                      <div style={{ fontSize: 12, color: "var(--muted)", lineHeight: 1.7 }}>
                        建书时将在同一事务中持久化内核、圣经、初始状态、架构战略蓝图与章节路标，
                        并确定性初始化运行时状态机（Runtime State v2.0，版本 0），随后直接进入导演台。
                      </div>
                      <div className="ob-actions">
                        <button
                          className="primary"
                          onClick={finalize}
                          disabled={saving || !genesis || !architecture}
                          style={{ padding: "8px 22px" }}
                        >
                          {busy === "finalize" ? "正在同步设定并建书..." : "确认并建书 →"}
                        </button>
                        <span className="ob-note">
                          {structuralContract ? "历史契约（旧结构，只读）" : "基础契约就绪"}
                          {" · 运行时状态机版本 0 待初始化"}
                        </span>
                      </div>
                    </div>
                  ) : (
                    <div className="ob-empty-hint">先生成第一章局面卡，才能建书。</div>
                  )}
                </StageBlock>
              </div>
            )}
          </div>

          {/* Footer Actions */}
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
