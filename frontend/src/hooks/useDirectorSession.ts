/**
 * @deprecated
 * Legacy Beat Mode has been decommissioned.
 * Director Desk now directly runs Director v3.0 (Dynamic Scene Execution Tier).
 * This hook is preserved as an inert stub for backward compatibility.
 */

export interface ActiveSessionState {
  id: string;
  project_id: string;
  chapter_id: string;
  status: "active" | "concluded" | "closed";
  base_state_version: number;
}

export function useDirectorSession(_args: {
  projectId: string;
  chapterId: string;
  onChanged?: () => void;
}) {
  return {
    state: {
      session: null,
      phase: "closed" as const,
      roundNo: 1,
      options: [],
      optionsVersion: 0,
      turnId: null,
      stagedOption: null,
      busy: null,
      error: null,
      notice: null,
      customText: "",
      customDraft: null,
      historyTurns: [],
      scriptCards: null,
      filteredCount: 0,
      dropped: [],
      driftHint: null,
      degraded: false,
      degradeReason: null,
      degradeReasonText: null,
    },
    actions: {
      startSession: async () => {},
      generate: async () => {},
      reroll: async () => {},
      stage: () => {},
      commit: async () => {},
      commitStaged: async () => {},
      commitOption: async () => {},
      conclude: async () => {},
      setCustomText: () => {},
      draftCustom: async () => {},
      commitCustom: async () => {},
      discardCustom: () => {},
      loadScriptCards: async () => {},
      refreshCards: async () => {},
      ignoreDrift: async () => {},
      clearHistory: () => {},
    },
  };
}
