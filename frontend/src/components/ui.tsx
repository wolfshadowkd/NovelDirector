import { useState, type CSSProperties, type ReactNode } from "react";

/* ---------------------------------------------------------------- 版式基元
   全站只有这一套「卡片语法」：Panel 是分区，Item 是分区里的条目，SectionHead
   是分区标题，FieldRow 是只读字段行。故事圣经页先用起来，其余页面逐步换过来——
   原来每个页面各写一份 CARD/SUB_CARD 常量，圆角、底色、边框各差一点，
   拼在一起就像几个不同的应用。 */

export const PANEL_STYLE: CSSProperties = {
  backgroundColor: "var(--panel)",
  border: "1px solid var(--line)",
  borderRadius: 10,
  padding: "14px 16px",
};

export const ITEM_STYLE: CSSProperties = {
  backgroundColor: "var(--bg-soft)",
  border: "1px solid var(--line-soft)",
  borderRadius: 8,
  padding: "12px 14px",
  boxSizing: "border-box",
  minWidth: 0,
};

export const MUTED_TEXT: CSSProperties = {
  color: "var(--muted)",
  fontSize: 12,
  lineHeight: 1.6,
};

export const BODY_TEXT: CSSProperties = {
  color: "var(--text)",
  fontSize: 13,
  lineHeight: 1.65,
  whiteSpace: "pre-wrap",
  overflowWrap: "anywhere",
};

/**
 * 只读值的颜色。
 *
 * 「能改的」用 `--text`（亮），「只能看的」用 `--text-soft`（暗一档）——
 * 这是全站唯一的静态区分手段，不靠图标、不靠边框，扫一眼就知道哪些能动手。
 */
export const SOFT_TEXT: CSSProperties = {
  ...BODY_TEXT,
  color: "var(--text-soft)",
};

export function Panel({
  children,
  style,
  id,
}: {
  children: ReactNode;
  style?: CSSProperties;
  id?: string;
}) {
  return (
    <div id={id} style={{ ...PANEL_STYLE, ...style }}>
      {children}
    </div>
  );
}

export function ItemCard({
  children,
  style,
}: {
  children: ReactNode;
  style?: CSSProperties;
}) {
  return <div style={{ ...ITEM_STYLE, ...style }}>{children}</div>;
}

/**
 * 分区标题。
 *
 * `editable` 是这个分区里**有没有能改的值**：写了就是 `✎ 可编辑`，没写就是
 * `🔒 只读`。挂在标题上而不是每个字段上，是因为一个人物卡有十来个字段，
 * 每个都挂图标会变成一排小图钉；标题一处标清楚，字段只靠明暗区分。
 */
export function SectionHead({
  icon,
  title,
  count,
  hint,
  editable,
  actions,
}: {
  icon?: string;
  title: ReactNode;
  count?: number;
  hint?: string;
  editable?: boolean;
  actions?: ReactNode;
}) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        marginBottom: 10,
        paddingBottom: 8,
        borderBottom: "1px solid var(--line-soft)",
        minWidth: 0,
      }}
    >
      <span
        style={{
          fontSize: 13,
          fontWeight: 600,
          color: "var(--text)",
          whiteSpace: "nowrap",
          display: "inline-flex",
          alignItems: "center",
          gap: 6,
        }}
      >
        {icon && <span>{icon}</span>}
        {title}
      </span>
      {count !== undefined && (
        <span
          style={{
            fontSize: 11,
            color: "var(--muted)",
            fontFamily: "var(--mono)",
            backgroundColor: "rgba(255,255,255,0.03)",
            border: "1px solid var(--line-soft)",
            borderRadius: 999,
            padding: "0 6px",
            lineHeight: "16px",
          }}
        >
          {count}
        </span>
      )}
      {editable !== undefined && (
        <Badge tone={editable ? "accent" : "neutral"}>
          {editable ? "✎ 可编辑" : "🔒 只读"}
        </Badge>
      )}
      {hint && (
        <span
          title={hint}
          style={{
            marginLeft: "auto",
            fontSize: 11,
            color: "var(--muted)",
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
            maxWidth: "46%",
          }}
        >
          {hint}
        </span>
      )}
      {actions && <div style={{ marginLeft: hint ? 8 : "auto", flexShrink: 0 }}>{actions}</div>}
    </div>
  );
}

/**
 * 只读字段行：与 `EditableFieldCard` 的 `inline` 版式对齐（标签上、值下），
 * 差别只在值的颜色（暗一档）和没有悬停反馈。
 *
 * `lock` 用于「同一块里既有能改的也有不能改的」——这时候分区级标签不够用，
 * 得逐个标出来，否则作者会去点一个点不动的地方。
 */
export function FieldRow({
  label,
  value,
  lock = false,
  style,
}: {
  label: ReactNode;
  value?: ReactNode;
  lock?: boolean;
  style?: CSSProperties;
}) {
  const content = textOf(value);
  if (!content) return null;
  return (
    <div
      style={{
        // 横向不留内边距：卡片本身已经有 12/14 的内边距，这里再加 8 会让字段
        // 正文比标题更靠右——同一张卡里文字左边界不齐，读起来像两栏。
        padding: "5px 0",
        minWidth: 0,
        ...style,
      }}
    >
      <div
        style={{
          fontSize: 11,
          color: "var(--muted)",
          letterSpacing: "0.02em",
          display: "flex",
          alignItems: "center",
          gap: 4,
        }}
      >
        {label}
        {lock && (
          <span title="只读字段" style={{ opacity: 0.5, fontSize: 10 }}>
            🔒
          </span>
        )}
      </div>
      <div style={SOFT_TEXT}>{content}</div>
    </div>
  );
}

function textOf(value: ReactNode): ReactNode {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(textOf).filter(Boolean).join("、");
  return value;
}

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
