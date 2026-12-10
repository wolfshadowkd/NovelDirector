/**
 * 向导步骤的状态圆点。
 *
 * 为什么不显示序号：步骤顺序与数量还会变。数字写进界面后，每次调整都要全仓库
 * 对号，而且作者真正需要的是「这一步做到哪了」，不是「它是第几个」。
 *
 * 四种状态刻意分开：
 * - done：已完成（可回看）
 * - current：此刻正在做
 * - pending：已解锁，还没开始
 * - locked：前置未满足，暂时进不去
 */
export type StepStatus = "done" | "current" | "pending" | "locked";

const STATUS_LABEL: Record<StepStatus, string> = {
  done: "已完成",
  current: "执行中",
  pending: "未开始",
  locked: "未解锁",
};

export function StepStatusDot({
  status,
  size = "medium",
}: {
  status: StepStatus;
  /** 补充入口用小一号，弱化视觉权重。 */
  size?: "medium" | "small";
}) {
  return (
    <span
      className={`step-dot is-${status} is-${size}`}
      aria-hidden="true"
      data-status={status}
    >
      {status === "done" ? "✓" : null}
    </span>
  );
}

/** 圆点本身是装饰，状态必须同时以文字给读屏与 tooltip。 */
export function stepStatusLabel(status: StepStatus): string {
  return STATUS_LABEL[status];
}
