import type { DocumentVersionEnvelope, ProjectDocPointer } from "../types";
import { Badge } from "./ui";

/**
 * 开书各步骤顶部的标题栏：图标 + 标题 + 版本状态 +（可选）文档级动作。
 *
 * 原来这套信息是 `DocumentVersionHeader` 的一张独立卡片，压在步骤标题下面：
 * 同一个名字出现两次，两句不同的说明各写一遍，「重新生成」还要和页面底部那行
 * 再重复一次。合并进这一条栏之后，标题、版本、说明、动作各只有一处。
 *
 * 审计结果不在这里：它属于正文区，见 `DocumentAuditPanel`。
 */
export interface GateDocumentActions {
  pointer?: ProjectDocPointer | null;
  envelope?: DocumentVersionEnvelope | null;
  onRegenerate?: () => void;
  onDiscardDraft?: () => void;
  onRunAudit?: () => void;
  /** 正在重新生成：按钮转圈 + 文案。 */
  isRegenerating?: boolean;
  /**
   * 只是这一会儿不能点（例如确认/保存正在写同一份草稿）。
   * 和 `isRegenerating` 分开：混在一起会让按钮在「正在确认」时显示成「重新生成中」。
   */
  regenerateDisabled?: boolean;
  isAuditing?: boolean;
  /** 重新生成会覆盖什么：写进 title，别等人点了才知道。 */
  regenerateHint?: string;
}

/** 草稿与已确认版本分叉了：这份草稿可以丢，已确认那份才是下游引用的对象。 */
function hasDraftFork(pointer: ProjectDocPointer | null | undefined): boolean {
  return Boolean(
    pointer &&
      pointer.confirmed_version !== null &&
      pointer.confirmed_version !== undefined &&
      pointer.working_version !== pointer.confirmed_version,
  );
}

export function GateTitleBar({
  icon,
  heading,
  desc,
  document,
}: {
  icon?: string;
  heading: string;
  desc: string;
  document?: GateDocumentActions;
}) {
  const pointer = document?.pointer ?? null;
  const envelope = document?.envelope ?? null;
  const forked = hasDraftFork(pointer);
  const isOutdated = envelope?.lifecycle_status === "outdated";
  const confirmedVersion = pointer?.confirmed_version ?? null;
  const showActions = Boolean(
    document?.onRegenerate || document?.onRunAudit || (forked && document?.onDiscardDraft),
  );

  return (
    <div className="onboarding-content-head">
      <div className="gate-title-row">
        <div className="gate-title">
          {icon && (
            <span className="gate-icon" aria-hidden="true">
              {icon}
            </span>
          )}
          <h3>{heading}</h3>

          {pointer && (
            <>
              {forked ? (
                <Badge tone="accent">
                  草稿 v{pointer.working_version}（当前生效基线：v{confirmedVersion}）
                </Badge>
              ) : confirmedVersion ? (
                <Badge tone="good">已确认 v{confirmedVersion}</Badge>
              ) : (
                <Badge tone="accent">草稿 v{pointer.working_version}（未确认）</Badge>
              )}
            </>
          )}

          {isOutdated && (
            <span title={envelope?.outdated_reason || "上游设定已更新"}>
              <Badge tone="bad">⚠️ 上游已变更 · 待同步</Badge>
            </span>
          )}
        </div>

        {showActions && document && (
          <div className="gate-actions">
            {document.onRegenerate && (
              <button
                type="button"
                className="gate-action is-regenerate"
                disabled={Boolean(document.isRegenerating || document.regenerateDisabled)}
                onClick={document.onRegenerate}
                title={document.regenerateHint}
              >
                {document.isRegenerating ? "重新生成中..." : "🔄 重新生成"}
              </button>
            )}

            {forked && document.onDiscardDraft && (
              <button
                type="button"
                className="gate-action is-discard"
                onClick={document.onDiscardDraft}
                title="丢弃当前草稿，回到已确认版本；已确认版本不会被改动"
              >
                放弃本次草稿，还原至 v{confirmedVersion}
              </button>
            )}

            {document.onRunAudit && (
              <button
                type="button"
                className="gate-action is-audit"
                disabled={document.isAuditing}
                onClick={document.onRunAudit}
                title="双层一致性审计：这份设定自身是否自洽，以及是否还跟得上上游"
              >
                {document.isAuditing ? "审计中..." : "🔍 运行语义审计"}
              </button>
            )}
          </div>
        )}
      </div>

      {desc && <p>{desc}</p>}
    </div>
  );
}
