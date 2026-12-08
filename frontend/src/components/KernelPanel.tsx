import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type {
  AuditReport,
  DocumentVersionEnvelope,
  ProjectDocPointer,
  StoryKernel,
  WarningFixResult,
} from "../types";
import { DocumentAuditPanel } from "./DocumentAuditPanel";
import { GateTitleBar } from "./GateTitleBar";
import { KernelEditor } from "./KernelEditor";
import { Empty, errorText, Spinner } from "./ui";

/**
 * 建书后的「故事内核」页。
 *
 * 与立项第 2 步是同一份文档、同一套编辑链路：字段改动走
 * `PATCH /docs/kernel/field` 落进文档草稿，确认后才升内核版本。差别只在
 * 入口——这里没有“生成”，因为身份已经定了；作者回来是为了修正。
 *
 * 建书前的确认动作由 `confirm_kernel` 承担：它会同时派生契约条款。所以这里
 * 的「应用修订」不能只调通用的 `/docs/kernel/confirm`——那只确认文档信封，
 * `projects.kernel` 仍是旧内容，下游会继续读旧身份。两步必须一起走。
 */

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

export function KernelPanel({ projectId }: { projectId: string }) {
  const [kernel, setKernel] = useState<StoryKernel | null>(null);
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
      const res = await api.getDocumentEnvelope(projectId, "kernel");
      setPointer(res.pointer);
      setEnvelope(res.envelope);
      setAudit(res.audit ?? null);
      if (res.envelope?.data && isKernelDocument(res.envelope.data)) {
        setKernel(res.envelope.data);
      } else {
        // 老项目没有内核文档信封：退到 projects.kernel 只读展示，并允许
        // 用当前内容补一份草稿，别把「没有信封」显示成「没有内核」。
        const view = await api.getKernel(projectId);
        setKernel(view.kernel);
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
  // 没有已确认基线也算「待确认」：否则页面能改、却没有任何地方让改动生效。
  const needsConfirm = Boolean(
    pointer && (pointer.confirmed_version == null || forked),
  );

  async function runAudit() {
    if (!envelope) return;
    setBusy("audit");
    setError("");
    try {
      // 手点按钮 = 「再查一遍」：必须跳过缓存，否则内容没变时后端直接回同一份
      // 结论，页面上什么都看不到。
      setAudit(await api.auditDocument(projectId, "kernel", { force: true }));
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
      const res = await api.fixDocumentWarnings(projectId, "kernel", pointer.working_version);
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
      const res = await api.fixDocumentConflicts(projectId, "kernel", pointer.working_version);
      setFix(res.fix);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function discardDraft() {
    if (!window.confirm("放弃草稿会丢弃未确认的内核修改，恢复为已确认版本。继续？")) {
      return;
    }
    setBusy("discard");
    setError("");
    setNotice("");
    try {
      await api.discardDocumentDraft(projectId, "kernel");
      setFix(null);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  async function createDraft() {
    if (!kernel) return;
    setBusy("draft");
    setError("");
    try {
      await api.resetDocumentDraft(
        projectId,
        "kernel",
        kernel as unknown as Record<string, unknown>,
      );
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  /**
   * 应用修订：文档信封确认 + 内核升版/派生契约，两步缺一不可。
   *
   * 第二步会让 `projects.contract_version` 前移；`contract_documents` 里对应的
   * 新版本要重新编译才会出现，所以明确告诉作者去「创作契约」重建，而不是
   * 让页面静默显示成“老项目没有契约文档”。
   */
  async function applyRevision() {
    if (!pointer) return;
    const ok = window.confirm(
      "应用内核修订会：\n" +
        "· 升一版故事内核（版本历史保留）；\n" +
        "· 由新内核重新派生契约条款；\n" +
        "· 已确认的「创作契约」文档需要重新编译才能对应新版本。\n\n是否继续？",
    );
    if (!ok) return;
    setBusy("apply");
    setError("");
    setNotice("");
    try {
      await api.confirmDocument(projectId, "kernel", pointer.working_version, true);
      const fresh = await api.getDocumentEnvelope(projectId, "kernel");
      const data = fresh.envelope?.data;
      if (!data || !isKernelDocument(data)) {
        throw new Error("内核内容不完整，无法应用修订。");
      }
      await api.confirmArchitectureKernel(projectId, {
        kernel: data as unknown as Record<string, unknown>,
      });
      // 确认即接受这份审计结论：旧警告不再属于待办。服务端也会随确认清掉审计
      // 缓存（下一次 `load` 读到的就是空的），这里先本地清一遍，避免刷新请求
      // 失败时页面上还挂着已经处理过的黄条。
      setAudit(null);
      setFix(null);
      setNotice(
        "内核修订已应用：内核升版，契约条款已按新身份重新派生。请到「创作契约」重新编译并确认那一版文档。",
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
      await load();
    }
  }

  if (loading && !kernel) {
    return <Spinner label="正在加载故事内核…" />;
  }

  if (!kernel) {
    return error ? <p className="error-box">{error}</p> : <Empty>这本书还没有故事内核。</Empty>;
  }

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <GateTitleBar
        icon="🧬"
        heading="故事内核（Story Kernel）"
        desc="全书的身份与核心事实。修改会先存为草稿，点「应用修订」才升版；应用后由新内核重新派生契约条款。"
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

      {!envelope && (
        <div className="callout">
          <div>
            <h4>这份内核还没有可编辑的文档版本</h4>
            <p className="muted small">
              项目里的内核内容存在，但缺少文档信封（早期建的书）。可以按当前内容补一份草稿，
              之后就能逐字段修订、审计与放弃草稿。
            </p>
            <button className="ghost" onClick={createDraft} disabled={busy !== null}>
              {busy === "draft" ? <Spinner label="创建中…" /> : "创建可编辑草稿"}
            </button>
          </div>
        </div>
      )}

      {envelope && (
        <DocumentAuditPanel
          auditReport={audit}
          onFixWarnings={fixWarnings}
          onFixConflicts={fixConflicts}
          isFixingWarnings={busy === "fix-warnings"}
          isFixingConflicts={busy === "fix-conflicts"}
          fixResult={fix}
          data={kernel}
        />
      )}

      {needsConfirm && (
        <div className="callout">
          <div>
            <h4>
              {forked
                ? `草稿 v${pointer?.working_version} 尚未生效`
                : "这份内核还没有确认过"}
            </h4>
            <p className="muted small">
              {forked
                ? `当前生效的是 v${pointer?.confirmed_version}。`
                : "确认后它才成为这本书的身份基线。"}
              应用修订会把当前内容升成新的一版，并重新派生契约条款。
            </p>
            <button
              className="primary"
              onClick={applyRevision}
              disabled={busy !== null}
            >
              {busy === "apply" ? (
                <Spinner label="应用中…" />
              ) : forked ? (
                "应用内核修订"
              ) : (
                "确认这份内核"
              )}
            </button>
          </div>
        </div>
      )}

      <KernelEditor
        kernel={kernel}
        onChange={setKernel}
        projectId={envelope ? projectId : undefined}
        fieldSources={envelope?.field_sources}
        workingVersion={pointer?.working_version || 1}
        onRefreshEnvelope={load}
      />
    </div>
  );
}
