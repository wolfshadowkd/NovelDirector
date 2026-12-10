import type { ReactNode } from "react";

import { StepStatusDot } from "./StepStatusDot";

/**
 * 建书页的阶段块（StageBlock）。
 *
 * 为什么要有它：一屏里同时摊开「架构卡 + 三章细纲 + Bible 补丁 + 就绪卡」，
 * 作者永远不知道自己现在该点哪一个按钮。于是把一步之内再切成若干阶段，
 * **只有当前该动手的那一个默认展开**，已完成的收成一行摘要。
 *
 * 三种状态刻意分开：`done`（已确认，可回看）/ `active`（现在该做这个）/
 * `locked`（前置未满足）。`locked` 不隐藏，因为「下一步要什么」本身就是信息。
 */
export type StageStatus = "done" | "active" | "locked" | "optional";

const STATUS_META: Record<StageStatus, { label: string; tone: string; icon: string }> = {
  done: { label: "已完成", tone: "good", icon: "✓" },
  active: { label: "待处理", tone: "accent", icon: "●" },
  locked: { label: "未解锁", tone: "neutral", icon: "🔒" },
  /** 有默认值、改不改都行的分区：不该占用「待处理」的视觉权重。 */
  optional: { label: "可调整", tone: "neutral", icon: "·" },
};

export function StageBlock({
  title,
  summary,
  status,
  open,
  onToggle,
  actions,
  children,
  extra,
}: {
  title: string;
  /** 收起时也要能看懂的一行摘要。 */
  summary?: ReactNode;
  status: StageStatus;
  open: boolean;
  onToggle: () => void;
  /** 标题栏右侧的额外按钮（例如「换一批」）。不占正文一行。 */
  actions?: ReactNode;
  children: ReactNode;
  /** 标题右侧的附加信息（例如版本徽章）。 */
  extra?: ReactNode;
}) {
  const meta = STATUS_META[status];
  return (
    <section className={`stage-block is-${status}${open ? " is-open" : ""}`}>
      <header className="stage-head" onClick={onToggle} role="button" tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggle();
          }
        }}
      >
        <div className="stage-title">
          <div className="stage-title-row">
            <b>{title}</b>
            <span className={`stage-status is-${meta.tone}`}>
              {meta.icon} {meta.label}
            </span>
            {extra}
          </div>
          {summary && <div className="stage-summary">{summary}</div>}
        </div>
        {actions && (
          <div className="stage-head-actions" onClick={(e) => e.stopPropagation()}>
            {actions}
          </div>
        )}
        <span className="stage-caret" aria-hidden>
          {open ? "▾" : "▸"}
        </span>
      </header>
      {open && <div className="stage-body">{children}</div>}
    </section>
  );
}

/**
 * 一步之内的阶段切换条。默认高亮「当前该做的那一个」，
 * 已完成的阶段可以点进去回看——回看不触发任何重新生成。
 */
export function StageNav<T extends string>({
  items,
  value,
  onChange,
}: {
  items: { key: T; label: string; done?: boolean; locked?: boolean }[];
  value: T;
  onChange: (key: T) => void;
}) {
  return (
    <nav className="stage-nav">
      {items.map((item) => (
        <button
          key={item.key}
          type="button"
          className={[
            "stage-nav-item",
            value === item.key ? "is-current" : "",
            item.done ? "is-done" : "",
            item.locked ? "is-locked" : "",
          ]
            .filter(Boolean)
            .join(" ")}
          onClick={() => onChange(item.key)}
          disabled={item.locked}
          aria-current={value === item.key ? "step" : undefined}
          title={item.locked ? "前置条件未满足" : item.label}
        >
          <StepStatusDot
            size="small"
            status={
              item.done
                ? "done"
                : item.locked
                  ? "locked"
                  : value === item.key
                    ? "current"
                    : "pending"
            }
          />
          {item.label}
        </button>
      ))}
    </nav>
  );
}
