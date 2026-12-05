import { useEffect, useState } from "react";
import { api } from "../api";
import type { ValidationIssue } from "../types";
import { Badge, Card, Empty, errorText, formatTime } from "./ui";

/**
 * 校验历史：每一轮确定性校验的结果留档。
 *
 * 它原先挂在「创作流水线」那一栏里。那一栏承载的是「这一章走到哪一步」的
 * 阶段按钮，历史记录反而被挤在底部；删掉那一栏后，作者找「这一章为什么被
 * 拦」最自然的落点是校审台，所以搬进「正文与校审」的侧栏。
 *
 * blocking 只来自确定性检查（版本过期 / 章节已定稿 / 重复序号…），模型给的
 * 问题一律压到 warning 以下——这里按原始 severity 着色，不改判。
 */

const SEVERITY_TONE: Record<string, "bad" | "warn" | "neutral"> = {
  blocking: "bad",
  warning: "warn",
  advisory: "neutral",
  info: "neutral",
};

function issueTone(issue: ValidationIssue): "bad" | "warn" | "neutral" {
  if (issue.severity === "blocking") return SEVERITY_TONE.blocking;
  return SEVERITY_TONE[issue.severity] ?? "neutral";
}

export function ValidationHistoryPanel({ projectId }: { projectId: string }) {
  const [items, setItems] = useState<Array<Record<string, unknown>>>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [issues, setIssues] = useState<ValidationIssue[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setError("");
    api
      .listValidations(projectId, 20)
      .then((res) => {
        if (!cancelled) setItems(res.items as unknown as Array<Record<string, unknown>>);
      })
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  const open = (runId: string) => {
    setSelected(runId);
    api
      .getValidation(projectId, runId)
      .then((run) => setIssues(run.issues ?? []))
      .catch((err) => setError(errorText(err)));
  };

  return (
    <Card title="校验历史" subtitle="blocking 由代码计算；模型问题一律压到 warning 以下。">
      {error && <div className="error-box">{error}</div>}
      {items.length === 0 ? (
        <Empty>还没有校验记录。</Empty>
      ) : (
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {items.map((item) => (
            <li key={String(item.id)}>
              <button className="ghost" onClick={() => open(String(item.id))}>
                {String(item.target_object_type)} · {String(item.overall_status)}
              </button>
              <span className="muted small">
                {" "}
                {formatTime(String(item.created_at ?? ""))} ·{" "}
                {(item.blocking_issue_ids as string[] | undefined)?.length ?? 0} blocking
              </span>
            </li>
          ))}
        </ul>
      )}
      {selected && issues.length > 0 && (
        <ul style={{ marginTop: 12, paddingLeft: 18 }}>
          {issues.map((issue) => (
            <li key={issue.issue_id}>
              <Badge tone={issueTone(issue)}>{issue.severity}</Badge> [{issue.issue_type}]{" "}
              {issue.description}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
