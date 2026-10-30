/**
 * 导演台会话状态机 —— 唯一写入者（评审 D4 / §2.4）。
 *
 * 旧实现的状态有两个写入方：`useEffect([stateVersion])` 在每次提交后重新拉取，
 * 提交函数自己又写一遍 options / version / turn。两边都写，谁后到谁赢，于是
 * 出现「刚生成就提示选项过期」「轮次跳两格」「预演结果显示在上一个选项上」。
 *
 * 这个 hook 的规则只有三条：
 *
 * 1. **只有它能改会话状态**。组件只读 `state` 并调用 `actions`。
 * 2. **版本来自服务端返回体**，不再用前端的 `stateVersion` 猜（P0-3）。
 * 3. **请求带序号**：晚到的旧响应一律丢弃，不会覆盖新状态。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api";
import type {
  ActiveSessionState,
  CommitResult,
  CustomDraft,
  DirectorOption,
  DirectorOptionBatch,
  DirectorPreview,
  DirectorSession,
  DriftHint,
  ScriptCardsResponse,
} from "../types";
import { errorText } from "../components/ui";

export type DirectorPhase =
  | "idle" // 还没开会话
  | "loading" // 首次恢复/生成中
  | "ready" // 有选项可选
  | "staged" // 选中了一个选项，正在预演/确认
  | "custom" // 自定义草案待确认
  | "committed" // 上一轮已提交，等下一批选项
  | "closed"; // 会话已收束

export interface DirectorState {
  session: DirectorSession | null;
  phase: DirectorPhase;
  options: DirectorOption[];
  /** 这批选项依据的状态版本（来自服务端）。 */
  optionsVersion: number | null;
  roundNo: number;
  turnNo: number;
  turnId: string | null;
  filteredCount: number;
  degraded: boolean;
  dropped: Array<{ title?: string; reason?: string }>;
  stagedOption: DirectorOption | null;
  preview: DirectorPreview | null;
  customText: string;
  customDraft: CustomDraft | null;
  driftHint: DriftHint | null;
  driftVersion: number | null;
  scriptCards: ScriptCardsResponse | null;
  busy: string | null;
  error: string;
  notice: string;
}

const INITIAL: DirectorState = {
  session: null,
  phase: "idle",
  options: [],
  optionsVersion: null,
  roundNo: 0,
  turnNo: 1,
  turnId: null,
  filteredCount: 0,
  degraded: false,
  dropped: [],
  stagedOption: null,
  preview: null,
  customText: "",
  customDraft: null,
  driftHint: null,
  driftVersion: null,
  scriptCards: null,
  busy: null,
  error: "",
  notice: "",
};

function applyBatch(state: DirectorState, batch: DirectorOptionBatch): DirectorState {
  return {
    ...state,
    options: batch.options,
    optionsVersion: batch.state_version,
    roundNo: batch.round_no,
    turnNo: batch.turn_no,
    turnId: batch.turn_id ?? null,
    filteredCount: batch.filtered_count ?? 0,
    degraded: Boolean(batch.degraded),
    dropped: batch.dropped ?? [],
    stagedOption: null,
    preview: null,
    customDraft: null,
    phase: batch.options.length ? "ready" : "committed",
  };
}

export function useDirectorSession({
  projectId,
  chapterId,
  onChanged,
}: {
  projectId: string;
  chapterId: string;
  /** 提交成功后通知外层刷新项目级数据（章节完成度、状态版本等）。 */
  onChanged: () => void;
}) {
  const [state, setState] = useState<DirectorState>(INITIAL);

  // 请求序号：只有最新一次请求的响应可以落地。
  const seq = useRef(0);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const patch = useCallback((next: Partial<DirectorState>) => {
    setState((prev) => ({ ...prev, ...next }));
  }, []);

  const loadScriptCards = useCallback(async () => {
    try {
      const cards = await api.getScriptCards(projectId, chapterId);
      if (mounted.current) setState((prev) => ({ ...prev, scriptCards: cards }));
    } catch {
      // 脚本卡是辅助视图，失败不影响推进。
    }
  }, [projectId, chapterId]);

  /** 从服务端恢复现场（刷新页面、切章、切回标签页都走这里）。 */
  const restore = useCallback(async () => {
    const ticket = ++seq.current;
    setState((prev) => ({ ...prev, phase: "loading", error: "" }));
    try {
      const restored: ActiveSessionState = await api.getActiveSession(projectId, chapterId);
      if (!mounted.current || ticket !== seq.current) return;
      if (!restored.session) {
        setState((prev) => ({ ...INITIAL, scriptCards: prev.scriptCards }));
        return;
      }
      const session = restored.session;
      setState((prev) => ({
        ...prev,
        session,
        options: restored.options ?? [],
        optionsVersion: restored.options_state_version,
        roundNo: restored.round_no ?? 1,
        turnNo: restored.turn_no ?? 1,
        turnId: restored.turn_id ?? null,
        filteredCount: restored.filtered_count ?? 0,
        phase:
          session.status !== "active"
            ? "closed"
            : (restored.options?.length ?? 0) > 0
              ? "ready"
              : "committed",
        error: "",
      }));
    } catch (err) {
      if (!mounted.current || ticket !== seq.current) return;
      setState((prev) => ({ ...prev, phase: "idle", error: errorText(err) }));
    }
  }, [projectId, chapterId]);

  // 只按「项目 + 章节」重载。**不再挂 stateVersion**：那会在每次提交后触发一次
  // 与提交函数互相覆盖的重载（评审 §2.4）。
  useEffect(() => {
    void restore();
    void loadScriptCards();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, chapterId]);

  const startSession = useCallback(async () => {
    setState((prev) => ({ ...prev, busy: "session", error: "", notice: "" }));
    try {
      const created = await api.createSession(projectId, chapterId);
      if (!mounted.current) return;
      setState((prev) => ({
        ...prev,
        session: created,
        phase: "loading",
        options: [],
        optionsVersion: null,
        roundNo: 1,
        turnNo: 1,
        stagedOption: null,
        preview: null,
        customDraft: null,
        driftHint: null,
      }));
      const ticket = ++seq.current;
      const batch = await api.generateOptions(projectId, created.id);
      if (!mounted.current || ticket !== seq.current) return;
      setState((prev) => applyBatch({ ...prev, busy: null }, batch));
    } catch (err) {
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
    }
  }, [projectId, chapterId]);

  const generate = useCallback(
    async ({ reroll = false }: { reroll?: boolean } = {}) => {
      const sessionId = state.session?.id;
      if (!sessionId) return;
      setState((prev) => ({
        ...prev,
        busy: reroll ? "reroll" : "options",
        error: "",
        notice: "",
      }));
      const ticket = ++seq.current;
      try {
        const batch = reroll
          ? await api.rerollOptions(projectId, sessionId)
          : await api.generateOptions(projectId, sessionId);
        if (!mounted.current || ticket !== seq.current) return;
        setState((prev) =>
          applyBatch(
            { ...prev, busy: null, notice: reroll ? "已换一批剧情推进方案。" : "" },
            batch,
          ),
        );
      } catch (err) {
        if (!mounted.current || ticket !== seq.current) return;
        setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
      }
    },
    [projectId, state.session?.id],
  );

  const stage = useCallback(
    async (option: DirectorOption) => {
      if (state.stagedOption?.id === option.id) {
        setState((prev) => ({ ...prev, stagedOption: null, preview: null, phase: "ready" }));
        return;
      }
      setState((prev) => ({
        ...prev,
        stagedOption: option,
        preview: null,
        customDraft: null,
        phase: "staged",
      }));
      // 预演走缓存 + 超时降级，失败不阻塞确认。
      try {
        const preview = await api.previewOption(projectId, option.id);
        if (!mounted.current) return;
        setState((prev) =>
          prev.stagedOption?.id === option.id ? { ...prev, preview } : prev,
        );
      } catch (err) {
        if (!mounted.current) return;
        setState((prev) =>
          prev.stagedOption?.id === option.id
            ? {
                ...prev,
                preview: {
                  text: null,
                  cached: false,
                  degraded: true,
                  reason: "preview_failed",
                  hint: errorText(err),
                },
              }
            : prev,
        );
      }
    },
    [projectId, state.stagedOption?.id],
  );

  /** 提交之后的统一收尾：刷新脚本卡 + 通知外层 + 生成下一轮。 */
  const afterCommit = useCallback(
    async (result: CommitResult, roundNo: number) => {
      await loadScriptCards();
      onChanged();
      const drift = result.drift_hint ?? null;
      if (result.chapter_goal_reached) {
        setState((prev) => ({
          ...prev,
          busy: null,
          phase: "closed",
          session: prev.session ? { ...prev.session, status: "closed" } : null,
          stagedOption: null,
          preview: null,
          customDraft: null,
          driftHint: drift,
          driftVersion: drift ? result.state_version : null,
          notice: "本章大纲目标已全覆盖达成，推进会话收束，正文渲染已解锁。",
        }));
        return;
      }
      setState((prev) => ({
        ...prev,
        busy: null,
        phase: "committed",
        options: [],
        optionsVersion: result.state_version,
        roundNo: roundNo + 1,
        turnNo: roundNo + 1,
        stagedOption: null,
        preview: null,
        customDraft: null,
        driftHint: drift,
        driftVersion: drift ? result.state_version : null,
        notice: `第 ${roundNo} 轮已提交，状态更新至 v${result.state_version}。正在基于新状态发散下一轮…`,
      }));
      // 下一轮选项由 hook 自己取，不依赖父组件的 stateVersion 变化。
      const sessionId = state.session?.id;
      if (!sessionId) return;
      const ticket = ++seq.current;
      try {
        const batch = await api.generateOptions(projectId, sessionId);
        if (!mounted.current || ticket !== seq.current) return;
        setState((prev) => applyBatch({ ...prev, busy: null }, batch));
      } catch (err) {
        if (!mounted.current || ticket !== seq.current) return;
        setState((prev) => ({
          ...prev,
          busy: null,
          phase: "committed",
          error: errorText(err),
        }));
      }
    },
    [projectId, state.session?.id, loadScriptCards, onChanged],
  );

  const commitStaged = useCallback(async () => {
    const sessionId = state.session?.id;
    const option = state.stagedOption;
    if (!sessionId || !option) return;
    setState((prev) => ({ ...prev, busy: `commit-${option.id}`, error: "", notice: "" }));
    try {
      const result = await api.selectOption(
        projectId,
        sessionId,
        option.id,
        state.optionsVersion,
      );
      if (!mounted.current) return;
      await afterCommit(result, state.roundNo || 1);
    } catch (err) {
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
    }
  }, [projectId, state.session?.id, state.stagedOption, state.optionsVersion, state.roundNo, afterCommit]);

  /** FR-DIR-05 第一步：只出草案，不动状态。 */
  const draftCustom = useCallback(async () => {
    const sessionId = state.session?.id;
    const text = state.customText.trim();
    if (!sessionId || !text) return;
    setState((prev) => ({ ...prev, busy: "custom-draft", error: "", notice: "" }));
    try {
      const draft = await api.draftCustomInput(projectId, sessionId, text);
      if (!mounted.current) return;
      setState((prev) => ({
        ...prev,
        busy: null,
        customDraft: draft,
        stagedOption: null,
        preview: null,
        phase: "custom",
      }));
    } catch (err) {
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
    }
  }, [projectId, state.session?.id, state.customText]);

  /** FR-DIR-05 第二步：作者确认后才落库。 */
  const commitCustom = useCallback(async () => {
    const sessionId = state.session?.id;
    const draft = state.customDraft;
    if (!sessionId || !draft) return;
    setState((prev) => ({ ...prev, busy: "custom-commit", error: "", notice: "" }));
    try {
      const result = await api.commitCustomDraft(
        projectId,
        sessionId,
        draft.option.id,
        draft.state_version,
      );
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, customText: "" }));
      await afterCommit(result.commit, draft.round_no || state.roundNo || 1);
    } catch (err) {
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
    }
  }, [projectId, state.session?.id, state.customDraft, state.roundNo, afterCommit]);

  const discardCustom = useCallback(() => {
    setState((prev) => ({
      ...prev,
      customDraft: null,
      phase: prev.options.length ? "ready" : "committed",
    }));
  }, []);

  const conclude = useCallback(async () => {
    const sessionId = state.session?.id;
    if (!sessionId) return;
    setState((prev) => ({ ...prev, busy: "conclude", error: "" }));
    try {
      const result = await api.concludeSession(projectId, sessionId);
      if (!mounted.current) return;
      onChanged();
      setState((prev) => ({
        ...prev,
        busy: null,
        phase: "closed",
        session: prev.session ? { ...prev.session, status: "closed" } : null,
        notice:
          `本章推进已由作者显式收束。结构完成度保持真实值 ` +
          `${Math.round(Number(result.structural_completion ?? 0) * 100)}%，不会被改成 100%。`,
      }));
    } catch (err) {
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
    }
  }, [projectId, state.session?.id, onChanged]);

  const ignoreDrift = useCallback(async () => {
    const hint = state.driftHint;
    if (!hint) return;
    setState((prev) => ({ ...prev, busy: "drift", error: "" }));
    try {
      await api.ignoreDrift(
        projectId,
        chapterId,
        state.driftVersion ?? state.optionsVersion ?? 0,
        "author_ignored_drift_hint",
      );
      if (!mounted.current) return;
      setState((prev) => ({
        ...prev,
        busy: null,
        driftHint: null,
        driftVersion: null,
        notice: "已记录：你选择保留这次偏离。它不会被撤销，随时可以在回滚里退回。",
      }));
    } catch (err) {
      if (!mounted.current) return;
      setState((prev) => ({ ...prev, busy: null, error: errorText(err) }));
    }
  }, [projectId, chapterId, state.driftHint, state.driftVersion, state.optionsVersion]);

  const setCustomText = useCallback((value: string) => {
    setState((prev) => ({ ...prev, customText: value }));
  }, []);

  const dismissNotice = useCallback(() => patch({ notice: "", error: "" }), [patch]);

  const actions = useMemo(
    () => ({
      restore,
      startSession,
      generate,
      reroll: () => generate({ reroll: true }),
      stage,
      commitStaged,
      draftCustom,
      commitCustom,
      discardCustom,
      conclude,
      ignoreDrift,
      setCustomText,
      dismissNotice,
      loadScriptCards,
    }),
    [
      restore,
      startSession,
      generate,
      stage,
      commitStaged,
      draftCustom,
      commitCustom,
      discardCustom,
      conclude,
      ignoreDrift,
      setCustomText,
      dismissNotice,
      loadScriptCards,
    ],
  );

  return { state, actions };
}
