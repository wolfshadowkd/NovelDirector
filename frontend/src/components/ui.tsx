import type { ReactNode } from "react";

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
