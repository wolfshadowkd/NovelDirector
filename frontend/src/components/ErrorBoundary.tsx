import React from "react";

/**
 * 渲染兜底：单个组件的形状错误不应该把整页打成黑屏。
 *
 * 这条边界是写给「数据与展示约定不一致」的：React 的未捕获渲染错误会让整棵
 * 树卸载，页面上只剩空白，作者看不到任何线索；日志里只有一次 200，因为后端
 * 其实成功了。有了边界，至少能看到是哪一步崩的、原始错误是什么。
 *
 * 注意它不是「吞掉错误」：错误仍然打印到 console，界面上也给出原文——
 * 只是把「整页消失」换成「这一块坏了，其他地方还能用」。
 */

interface Props {
  children: React.ReactNode;
  /** 哪一块坏了，显示在标题里，避免作者以为整页都废了。 */
  label?: string;
  onReset?: () => void;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends React.Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    // 控制台留全量堆栈：界面只放得下一行，排查要看组件栈。
    console.error(`[${this.props.label ?? "panel"}] 渲染失败`, error, info.componentStack);
  }

  private reset = (): void => {
    this.setState({ error: null });
    this.props.onReset?.();
  };

  render(): React.ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;

    return (
      <div
        style={{
          margin: 16,
          padding: "12px 14px",
          border: "1px solid #f8514955",
          borderLeft: "3px solid #f85149",
          borderRadius: 8,
          backgroundColor: "#0d1117",
          color: "#c9d1d9",
          fontSize: 13,
          lineHeight: 1.7,
        }}
      >
        <div style={{ fontWeight: 600, color: "#f85149", marginBottom: 6 }}>
          {this.props.label ?? "页面"}渲染失败
        </div>
        <div style={{ color: "#8b949e", fontSize: 12, marginBottom: 8 }}>
          后端请求可能是成功的，崩的是把数据画到页面这一步。错误原文：
        </div>
        <pre
          style={{
            margin: 0,
            padding: "8px 10px",
            borderRadius: 6,
            backgroundColor: "#161b22",
            color: "#ffa198",
            fontSize: 11,
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {error.message || String(error)}
        </pre>
        <button
          onClick={this.reset}
          style={{
            marginTop: 10,
            padding: "4px 12px",
            fontSize: 12,
            border: "1px solid #30363d",
            borderRadius: 6,
            backgroundColor: "#21262d",
            color: "#c9d1d9",
            cursor: "pointer",
          }}
        >
          重试这一块
        </button>
      </div>
    );
  }
}
