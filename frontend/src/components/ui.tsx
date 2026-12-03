import { useState, type CSSProperties, type ReactNode } from "react";

export function Badge({
  children,
  tone = "neutral",
}: {
  children: ReactNode;
  tone?: "neutral" | "good" | "warn" | "bad" | "accent";
}) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function Card({
  title,
  subtitle,
  actions,
  children,
  className = "",
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          <div>
            {title && <h3>{title}</h3>}
            {subtitle && <p className="muted small">{subtitle}</p>}
          </div>
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Spinner({ label = "处理中…" }: { label?: string }) {
  return (
    <span className="spinner" aria-label={label}>
      <span />
      {label}
    </span>
  );
}

export function Progress({ value }: { value: number }) {
  const clamped = Math.max(0, Math.min(100, value));
  return (
    <div className="progress" role="progressbar" aria-valuenow={clamped}>
      <span style={{ width: `${clamped}%` }} />
    </div>
  );
}

export type NoticeTone = "bad" | "warn" | "good" | "info";

/**
 * 页面级通知条（错误 / 已终止 / 数据缺口 / 成功提示）。
 *
 * 一律可关闭：这些条幅挂在正文上方，作者读完就挡视线；尤其是「已终止，
 * 可以直接重新执行」这种**不是故障**的提示，留着只会让页面看起来像出事了。
 *
 * 关闭状态由组件自己记，父级不用为每个条幅多存一个 boolean。要「换了内容就
 * 重新出现」，给组件一个跟内容绑定的 `key`（例如消息文本）——内容一变就重挂，
 * 关闭状态自然复位。父级若把来源状态清空（`onDismiss`），同一条消息再来一次
 * 也能重新弹出。
 */
export function Notice({
  children,
  tone = "warn",
  icon,
  dismissible = true,
  onDismiss,
  style,
}: {
  children: ReactNode;
  tone?: NoticeTone;
  icon?: ReactNode;
  dismissible?: boolean;
  onDismiss?: () => void;
  style?: CSSProperties;
}) {
  const [dismissed, setDismissed] = useState(false);
  if (dismissed) return null;
  return (
    <div
      className={`notice notice-${tone}`}
      role={tone === "bad" ? "alert" : "status"}
      style={style}
    >
      {icon && <span className="notice-icon">{icon}</span>}
      <div className="notice-body">{children}</div>
      {dismissible && (
        <button
          type="button"
          className="notice-close"
          aria-label="关闭提示"
          title="关闭"
          onClick={() => {
            setDismissed(true);
            onDismiss?.();
          }}
        >
          ×
        </button>
      )}
    </div>
  );
}

export function errorText(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

/**
 * 作者主动终止（后端返回 499 / `TASK_CANCELLED`）。
 *
 * 这不是故障，别塞进红色报错框——否则「我按了终止」会被界面说成「任务失败」，
 * 作者会以为是自己弄坏了什么。调用方据此改走中性的「已终止，可重新执行」提示。
 */
export function isTaskCancelled(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    (error as { code?: string }).code === "TASK_CANCELLED"
  );
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function statusTone(status: string): "neutral" | "good" | "warn" | "bad" | "accent" {
  if (["finalized", "published", "succeeded", "achieved"].includes(status)) return "good";
  if (["reviewing", "rendered", "directing", "active"].includes(status)) return "accent";
  if (["fixing", "invalidated", "failed"].includes(status)) return "warn";
  if (["rejected", "superseded", "archived"].includes(status)) return "bad";
  return "neutral";
}
