import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "../api";
import type {
  AuditReport,
  DocumentVersionEnvelope,
  NovelBibleV0,
  ProjectDocPointer,
  WarningFixResult,
} from "../types";
import { BibleCard } from "./BibleCard";
import { DocumentAuditPanel } from "./DocumentAuditPanel";
import { GateTitleBar } from "./GateTitleBar";
import { Empty, errorText, Spinner } from "./ui";

/**
 * 建书后的「故事圣经」页。
 *
 * 与立项第 3/5 步共用同一份文档信封：骨架期只展示骨架字段，扩写后展示细节，
 * 由服务端写进 data 的 `phase` 决定，前端不再自己推一套判据。
 *
 * 确认走 `onboarding/bible/confirm` 而不是通用 `/docs/bible/confirm`：
 * 前者会写新版本、跑 fail-closed 缺口检查、并把下游标记为 stale。后者只改
 * 文档信封，`bibles` 的版本生命周期不会跟着走。
 */

/** 后端 fail-closed 的「故事圣经还没补齐」。 */
function bibleClosureProblems(err: unknown): string[] | null {
  if (!(err instanceof ApiError) || err.code !== "HARD_VALIDATION_FAILED") return null;
  const details = err.details as { gate?: string; problems?: string[] } | undefined;
  if (details?.gate !== "bible_closure") return null;
  return Array.isArray(details.problems) ? details.problems : [];
}

export function BiblePanel({ projectId }: { projectId: string }) {
  const [bible, setBible] = useState<NovelBibleV0 | null>(null);
  const [envelope, setEnvelope] = useState<DocumentVersionEnvelope | null>(null);
  const [pointer, setPointer] = useState<ProjectDocPointer | null>(null);
  const [audit, setAudit] = useState<AuditReport | null>(null);
  const [fix, setFix] = useState<WarningFixResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api.getDocumentEnvelope(projectId, "bible");
      setPointer(res.pointer);
      setEnvelope(res.envelope);
      setAudit(res.audit ?? null);
      if (res.envelope?.data && typeof res.envelope.data === "object") {
        setBible(res.envelope.data as NovelBibleV0);
      } else {
        // 老项目没有 Bible 文档信封：退到 v3 聚合投影只读展示。
        const payload = (await api.getBible(projectId)) as { bible?: NovelBibleV0 };
        setBible(payload.bible ?? null);
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  const forked = Boolean(
    pointer?.confirmed_version != null &&
      pointer.working_version !== pointer.confirmed_version,
  );
  // 没有已确认基线（老项目 / 建书没走到这一步）也算「待确认」：不显示按钮的话，
  // 作者能在页面上逐字段改，却没有任何地方把改动变成生效版本。
  const needsConfirm = Boolean(
    pointer && (pointer.confirmed_version == null || forked),
  );
  // 判据优先用服务端写进 data 的 `phase`；老信封没有这个键时退回内容探测——
  // 只看 `lifecycle_status` 会在旧信封上把已扩写好的字段误藏起来。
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
  const phase: "skeleton" | "full" =
    bible?.phase === "skeleton"
      ? "skeleton"
      : bible?.phase === "expansion"
        ? "full"
        : bibleHasExpansion ||
            bible?.lifecycle_status === "expanded" ||
            bible?.lifecycle_status === "confirmed"
          ? "full"
          : "skeleton";

  async function runAudit() {
    if (!envelope) return;
    setBusy("audit");
    setError("");
    try {
      // 手点按钮 = 「再查一遍」：跳过缓存，别让 0ms 的相同结论看起来像没点。
      setAudit(await api.auditDocument(projectId, "bible", { force: true }));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function fixWarnings() {
    if (!pointer) return;
    setBusy("fix-warnings");
    setError("");
    try {
      const res = await api.fixDocumentWarnings(projectId, "bible", pointer.working_version);
      setFix(res.fix);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function fixConflicts() {
    if (!pointer) return;
    setBusy("fix-conflicts");
    setError("");
    try {
      const res = await api.fixDocumentConflicts(projectId, "bible", pointer.working_version);
      setFix(res.fix);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function discardDraft() {
    if (!window.confirm("放弃草稿会丢弃未确认的圣经修改，恢复为已确认版本。继续？")) {
      return;
    }
    setBusy("discard");
    setError("");
    setNotice("");
    try {
      await api.discardDocumentDraft(projectId, "bible");
      setFix(null);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function expand() {
    const ok = window.confirm(
      "补齐剩余扩写会基于当前内核与已确认的初始状态，生成尚未扩写的模块。\n" +
        "已扩写好的模块不会重跑。是否继续？",
    );
    if (!ok) return;
    setBusy("expand");
    setError("");
    setNotice("");
    try {
      // 扩写只接受未确认的工作版本（已确认的那版是基线，不能被覆写）。这里先
      // 复制一版草稿再扩写，而不是让作者看到「当前 Bible 已确认」的 409。
      if (bible && !forked) {
        await api.resetDocumentDraft(
          projectId,
          "bible",
          bible as unknown as Record<string, unknown>,
        );
      }
      await api.expandBible(projectId, {});
      setNotice("扩写完成。若仍有模块失败，可再次补齐；已成功的内容不会重跑。");
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function applyRevision() {
    if (!bible) return;
    setBusy("apply");
    setError("");
    setNotice("");
    try {
      await api.confirmArchitectureBible(
        projectId,
        bible as unknown as Record<string, unknown>,
        "建书后作者修订",
        false,
      );
      // 确认即接受这份审计结论：旧警告不再属于待办（服务端随确认清掉缓存）。
      setAudit(null);
      setFix(null);
      setNotice("故事圣经已确认：新版本已生效，下游被标记为需要复核。");
      await load();
    } catch (err) {
      const problems = bibleClosureProblems(err);
      if (problems && problems.length > 0) {
        const proceed = window.confirm(
          `故事圣经还有 ${problems.length} 处缺口，确认后正文只能现编：\n` +
            problems.slice(0, 10).map((item) => `· ${item}`).join("\n") +
            "\n\n仍然确认？",
        );
        if (proceed) {
          try {
            await api.confirmArchitectureBible(
              projectId,
              bible as unknown as Record<string, unknown>,
              "建书后作者修订（带缺口确认）",
              true,
            );
            setAudit(null);
            setFix(null);
            setNotice("故事圣经已带缺口确认。缺口会在下游写入时暴露，建议尽快补齐。");
            await load();
            return;
          } catch (retryErr) {
            setError(errorText(retryErr));
            return;
          }
        }
      }
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  if (loading && !bible) {
    return <Spinner label="正在加载故事圣经…" />;
  }

  if (!bible) {
    return error ? <p className="error-box">{error}</p> : <Empty>这本书还没有故事圣经。</Empty>;
  }

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <GateTitleBar
        icon="📖"
        heading="故事圣经（Story Bible）"
        desc="世界的骨架与细节。逐字段修改先存为草稿；确认后写新版本，并把下游标记为需要复核。"
        document={{
          pointer,
          envelope,
          onRunAudit: envelope ? runAudit : undefined,
          onDiscardDraft: forked ? discardDraft : undefined,
          isAuditing: busy === "audit",
        }}
      />

      {error && <p className="error-box">{error}</p>}
      {notice && <p className="notice-box">{notice}</p>}

      {envelope && (
        <DocumentAuditPanel
          auditReport={audit}
          onFixWarnings={fixWarnings}
          onFixConflicts={fixConflicts}
          isFixingWarnings={busy === "fix-warnings"}
          isFixingConflicts={busy === "fix-conflicts"}
          fixResult={fix}
          data={bible}
        />
      )}

      {phase === "skeleton" && (
        <div className="callout">
          <div>
            <h4>这份圣经仍停在骨架阶段</h4>
            <p className="muted small">
              骨架只包含世界前提、核心规则、关键人物与谜题。扩写会补齐外貌、声线、道具细节、
              三层揭示路径与常识基线；扩写以已确认的初始状态为对齐基准。
            </p>
            <button className="ghost" onClick={expand} disabled={busy !== null}>
              {busy === "expand" ? <Spinner label="扩写中…" /> : "补齐剩余扩写"}
            </button>
          </div>
        </div>
      )}

      {needsConfirm && (
        <div className="callout">
          <div>
            <h4>
              {forked
                ? `草稿 v${pointer?.working_version} 尚未生效`
                : "这份圣经还没有确认过"}
            </h4>
            <p className="muted small">
              {forked
                ? `当前生效的是 v${pointer?.confirmed_version}。`
                : "确认后它才成为建书基线；在此之前下游读到的是上一份可用内容。"}
              确认会把当前内容写成新的圣经版本；下游（初始状态 / 契约 / 架构）会被标记为
              需要复核，而不是自动重写。
            </p>
            <button className="primary" onClick={applyRevision} disabled={busy !== null}>
              {busy === "apply" ? (
                <Spinner label="确认中…" />
              ) : forked ? (
                "确认这份修订"
              ) : (
                "确认这份圣经"
              )}
            </button>
          </div>
        </div>
      )}

      <BibleCard
        bible={bible}
        projectId={envelope ? projectId : undefined}
        fieldSources={envelope?.field_sources}
        workingVersion={pointer?.working_version || 1}
        isConfirmedDoc={envelope?.lifecycle_status === "confirmed"}
        onRefreshEnvelope={load}
        phase={phase}
      />
    </div>
  );
}
