import { useState, type ReactNode } from "react";
import type { FactLevel, TaskStatus, Verdict } from "./api/contracts";
export const statusLabels: Record<TaskStatus, string> = {
  CREATED: "草稿",
  WAITING_USER: "待确认",
  RESEARCHING: "研究中",
  EXECUTING: "执行中",
  PAUSED: "已暂停",
  CANCELLING: "取消中",
  CANCELLED: "已取消",
  COMPLETED: "已完成",
  FAILED: "失败",
};
export const verdictLabels: Record<Verdict, string> = {
  VERIFIED_CONDITIONAL: "有条件验证通过",
  REPRODUCED_UNRESOLVED: "已复现，未解决",
  NOT_REPRODUCED: "未复现",
  INCONCLUSIVE: "证据不足",
  ENVIRONMENT_UNSUPPORTED: "环境不支持",
};
export function StatusBadge({ status }: { status: TaskStatus | Verdict }) {
  const tone =
    status === "COMPLETED" || status === "VERIFIED_CONDITIONAL"
      ? "success"
      : status === "FAILED" || status === "REPRODUCED_UNRESOLVED"
        ? "danger"
        : status === "WAITING_USER" || status === "INCONCLUSIVE"
          ? "warning"
          : status === "EXECUTING" || status === "RESEARCHING"
            ? "info"
            : "neutral";
  return (
    <span className={`badge ${tone}`}>
      {status in statusLabels
        ? statusLabels[status as TaskStatus]
        : verdictLabels[status as Verdict]}
    </span>
  );
}
export function FactLevelTag({ level }: { level: FactLevel }) {
  return (
    <span
      className={`badge ${level === "confirmed" ? "success" : level === "inferred" ? "info" : "neutral"}`}
    >
      {{ confirmed: "已确认", inferred: "推断", unknown: "未知" }[level]}
    </span>
  );
}
export function VersionTag({
  version,
  frozen = false,
}: {
  version: number;
  frozen?: boolean;
}) {
  return (
    <span className="badge neutral">
      v{version} · {frozen ? "已冻结" : "草稿"}
    </span>
  );
}
export function EmptyState({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      {children && <p>{children}</p>}
    </div>
  );
}
export function ErrorNotice({
  message,
  retry,
}: {
  message: string;
  retry?: () => void;
}) {
  return (
    <div className="notice error" role="alert">
      <span>{message}</span>
      {retry && <button onClick={retry}>重试</button>}
    </div>
  );
}
export function Skeleton() {
  return (
    <div className="skeleton" role="status" aria-label="正在加载">
      <span />
      <span />
      <span />
    </div>
  );
}
export function TerminalLogViewer({ lines }: { lines: string[] }) {
  const [filter, setFilter] = useState("");
  return (
    <div>
      <label className="field">
        筛选日志
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="输入关键字"
        />
      </label>
      <pre className="terminal" tabIndex={0} aria-label="终端日志">
        {lines
          .filter((line) => line.toLowerCase().includes(filter.toLowerCase()))
          .join("\n") || "暂无匹配日志"}
      </pre>
    </div>
  );
}
export function CodeDiffViewer({ diff }: { diff: string }) {
  return (
    <pre className="diff" tabIndex={0} aria-label="Unified Diff">
      {diff
        ? diff.split("\n").map((line, index) => (
            <span
              key={index}
              className={
                line.startsWith("+")
                  ? "added"
                  : line.startsWith("-")
                    ? "removed"
                    : ""
              }
            >
              {line || " "}
            </span>
          ))
        : "暂无文件改动"}
    </pre>
  );
}
