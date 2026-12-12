import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from "react";
import {
  AlertCircle,
  ArrowDownToLine,
  Check,
  CheckCircle2,
  Copy,
  FileCode2,
  HelpCircle,
  Inbox,
  Lock,
  RefreshCw,
  Search,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import type {
  FactLevel,
  TaskStatus,
  Verdict,
  WaitingReason,
} from "./api/contracts";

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

export const waitingReasonLabels: Record<WaitingReason, string> = {
  confirm_goal: "待确认目标",
  confirm_package: "待确认方案",
  budget_exhausted: "预算已耗尽",
  plan_change: "待确认方案变更",
  recovery_uncertain: "待确认恢复现场",
};

export const verdictLabels: Record<Verdict, string> = {
  VERIFIED_CONDITIONAL: "有条件验证通过",
  REPRODUCED_UNRESOLVED: "已复现，未解决",
  NOT_REPRODUCED: "未复现",
  INCONCLUSIVE: "证据不足",
  ENVIRONMENT_UNSUPPORTED: "环境不支持",
};

export const verdictDescriptions: Record<Verdict, string> = {
  VERIFIED_CONDITIONAL: "基线故障已复现，方案在限定环境与断言范围内全部通过。",
  REPRODUCED_UNRESOLVED: "原始故障已稳定复现，但候选方案未通过全部独立验证断言。",
  NOT_REPRODUCED: "在当前记录的环境与步骤下未能稳定复现原始故障。",
  INCONCLUSIVE: "部分证据或关键日志缺失，尚不足以给出确定性结论。",
  ENVIRONMENT_UNSUPPORTED: "目标依赖或运行时前提超出本地沙箱支持边界。",
};

type Tone = "success" | "info" | "warning" | "danger" | "neutral";

const toneStyles: Record<Tone, { pill: string; dot: string }> = {
  success: {
    pill: "bg-emerald-500/12 text-emerald-300 border-emerald-500/30",
    dot: "bg-emerald-400",
  },
  info: {
    pill: "bg-indigo-500/15 text-indigo-300 border-indigo-400/30",
    dot: "bg-indigo-400",
  },
  warning: {
    pill: "bg-amber-500/12 text-amber-300 border-amber-500/30",
    dot: "bg-amber-400",
  },
  danger: {
    pill: "bg-rose-500/12 text-rose-300 border-rose-500/30",
    dot: "bg-rose-400",
  },
  neutral: {
    pill: "bg-slate-400/10 text-slate-300 border-slate-400/20",
    dot: "bg-slate-400",
  },
};

export function statusTone(status: TaskStatus | Verdict): Tone {
  if (status === "COMPLETED" || status === "VERIFIED_CONDITIONAL")
    return "success";
  if (status === "FAILED" || status === "REPRODUCED_UNRESOLVED")
    return "danger";
  if (status === "WAITING_USER" || status === "INCONCLUSIVE") return "warning";
  if (status === "EXECUTING" || status === "RESEARCHING") return "info";
  return "neutral";
}

export function StatusBadge({
  status,
  size = "sm",
}: {
  status: TaskStatus | Verdict;
  size?: "sm" | "md";
}) {
  const tone = statusTone(status);
  const active = status === "EXECUTING" || status === "RESEARCHING";
  const label =
    status in statusLabels
      ? statusLabels[status as TaskStatus]
      : verdictLabels[status as Verdict];

  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border font-medium ${toneStyles[tone].pill} ${
        size === "md" ? "px-3 py-1 text-xs" : "px-2.5 py-0.5 text-[11px]"
      }`}
    >
      <span className="relative flex h-1.5 w-1.5 shrink-0">
        {active && (
          <span
            className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-75 ${toneStyles[tone].dot}`}
          />
        )}
        <span
          className={`relative inline-flex h-1.5 w-1.5 rounded-full ${toneStyles[tone].dot}`}
        />
      </span>
      {label}
    </span>
  );
}

export function FactLevelTag({ level }: { level: FactLevel }) {
  const config = {
    confirmed: {
      label: "已确认",
      tone: "success" as const,
      Icon: CheckCircle2,
    },
    inferred: {
      label: "推断",
      tone: "info" as const,
      Icon: Sparkles,
    },
    unknown: {
      label: "未知",
      tone: "neutral" as const,
      Icon: HelpCircle,
    },
  }[level];
  const { Icon } = config;
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-0.5 text-[11px] font-medium ${toneStyles[config.tone].pill}`}
    >
      <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
      {config.label}
    </span>
  );
}

export function VersionTag({
  version,
  frozen = false,
  prefix = "v",
}: {
  version: number;
  frozen?: boolean;
  prefix?: string;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums ${
        frozen
          ? "border-indigo-400/30 bg-indigo-500/12 text-indigo-300"
          : "border-[#2A3142] bg-[#171C28] text-[#A1A9BC]"
      }`}
    >
      {frozen && <Lock className="h-2.5 w-2.5 shrink-0" aria-hidden="true" />}
      {prefix}
      {version} · {frozen ? "已冻结" : "草稿"}
    </span>
  );
}

type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
type ButtonSize = "sm" | "md";

const buttonVariants: Record<ButtonVariant, string> = {
  primary:
    "bg-[#4F46E5] text-white border border-indigo-400/30 shadow-[0_1px_2px_rgba(0,0,0,0.4),inset_0_1px_0_rgba(255,255,255,0.14)] hover:bg-[#4338CA] active:bg-[#3730A3] disabled:bg-[#232744] disabled:text-[#8A92B2] disabled:border-[#2E3454] disabled:shadow-none",
  secondary:
    "bg-[#171C28] text-[#E5E7EB] border border-[#2C3448] hover:bg-[#1F2636] hover:border-[#3D4761] active:bg-[#151A26] disabled:bg-[#131722] disabled:text-[#6B7280] disabled:border-[#1E2433]",
  ghost:
    "bg-transparent text-[#A1A9BC] border border-transparent hover:bg-[#1A202E] hover:text-[#F3F4F6] disabled:text-[#5B6478] disabled:hover:bg-transparent",
  danger:
    "bg-rose-500/12 text-rose-300 border border-rose-500/30 hover:bg-rose-500/20 hover:border-rose-400/45 disabled:bg-rose-500/5 disabled:text-rose-300/45 disabled:border-rose-500/15",
};

const buttonSizes: Record<ButtonSize, string> = {
  sm: "h-8 px-2.5 text-xs gap-1.5 rounded-lg",
  md: "h-9 px-3.5 text-[13px] gap-2 rounded-lg",
};

export function Button({
  variant = "secondary",
  size = "md",
  className = "",
  type = "button",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  size?: ButtonSize;
}) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center font-medium transition-colors duration-150 whitespace-nowrap ${buttonVariants[variant]} ${buttonSizes[size]} ${className}`}
      {...props}
    />
  );
}

export function Panel({
  title,
  subtitle,
  icon,
  accentBar = false,
  headerRight,
  footer,
  noPadding = false,
  className = "",
  children,
}: {
  title: string;
  subtitle?: string;
  icon?: ReactNode;
  accentBar?: boolean;
  headerRight?: ReactNode;
  footer?: ReactNode;
  noPadding?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section
      className={`flex min-w-0 flex-col overflow-hidden rounded-xl border border-[#1F2533] bg-[#11151E] shadow-[0_1px_0_rgba(255,255,255,0.03)] ${className}`}
    >
      <header className="flex items-center justify-between gap-3 border-b border-[#1C2230] px-4 py-3">
        <div className="flex min-w-0 items-center gap-2.5">
          {accentBar && (
            <span
              className="h-4 w-1 shrink-0 rounded-full bg-indigo-500"
              aria-hidden="true"
            />
          )}
          {icon && (
            <span className="flex shrink-0 items-center text-[#818CF8]">
              {icon}
            </span>
          )}
          <div className="min-w-0">
            <h2 className="truncate text-[14px] font-semibold tracking-[-0.01em] text-[#F3F4F6]">
              {title}
            </h2>
            {subtitle && (
              <p className="truncate text-[11px] text-[#7C859B]">{subtitle}</p>
            )}
          </div>
        </div>
        {headerRight && (
          <div className="flex shrink-0 items-center gap-2">{headerRight}</div>
        )}
      </header>
      <div className={noPadding ? "flex-1" : "flex-1 p-4"}>{children}</div>
      {footer && (
        <footer className="border-t border-[#1C2230] bg-[#0E121A] px-4 py-3">
          {footer}
        </footer>
      )}
    </section>
  );
}

export function EmptyState({
  title,
  icon,
  children,
}: {
  title: string;
  icon?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-[#242B3B] bg-[#0E121A]/60 px-6 py-10 text-center">
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg border border-[#252C3D] bg-[#151A26] text-[#7C859B]">
        {icon ?? <Inbox className="h-5 w-5" aria-hidden="true" />}
      </div>
      <strong className="text-sm font-medium text-[#E5E7EB]">{title}</strong>
      {children && (
        <div className="mt-1.5 max-w-md text-xs leading-relaxed text-[#8B94A8]">
          {children}
        </div>
      )}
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
    <div
      className="flex items-center justify-between gap-4 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
      role="alert"
    >
      <div className="flex items-center gap-2.5">
        <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
        <span>{message}</span>
      </div>
      {retry && (
        <Button variant="danger" size="sm" onClick={retry}>
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </Button>
      )}
    </div>
  );
}

export function Skeleton() {
  return (
    <div
      className="space-y-4 rounded-xl border border-[#1F2533] bg-[#11151E] p-5"
      role="status"
      aria-label="正在加载"
    >
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="skeleton-bar h-20 rounded-lg" />
        ))}
      </div>
      <div className="skeleton-bar h-10 rounded-lg" />
      <div className="skeleton-bar h-44 rounded-lg" />
    </div>
  );
}

function classifyLogLine(line: string): string {
  const lower = line.toLowerCase();
  if (
    lower.includes("error") ||
    lower.includes("traceback") ||
    lower.includes("failed") ||
    line.includes("失败")
  ) {
    return "text-rose-300";
  }
  if (
    line.includes("已冻结") ||
    line.includes("通过") ||
    line.includes("完成") ||
    line.includes("Oracle")
  ) {
    return "text-emerald-300";
  }
  if (line.includes("实时样例") || line.includes("方案：")) {
    return "text-indigo-300";
  }
  return "text-[#D4DCEB]";
}

export function TerminalLogViewer({
  lines,
  statusText,
  isLive = false,
  footer,
}: {
  lines: string[];
  statusText?: string;
  isLive?: boolean;
  footer?: ReactNode;
}) {
  const [filter, setFilter] = useState("");
  const [follow, setFollow] = useState(true);
  const [copied, setCopied] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return lines
      .map((line, idx) => ({ line, idx }))
      .filter(({ line }) => !q || line.toLowerCase().includes(q));
  }, [lines, filter]);

  useEffect(() => {
    if (follow && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [filtered.length, follow]);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(filtered.map((item) => item.line).join("\n"));
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="flex flex-col overflow-hidden rounded-xl border border-[#1F2533] bg-[#080A0F]">
      {/* IDE Terminal Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1A202D] bg-[#0E1118] px-3 py-2">
        <div className="flex items-center gap-2">
          <Terminal className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
          <span className="font-mono text-xs font-medium text-[#E5E7EB]">
            sandbox.log
          </span>
          {statusText && (
            <span
              role="status"
              className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                isLive
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-[#262E40] bg-[#151A25] text-[#9CA3B4]"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  isLive ? "animate-pulse bg-emerald-400" : "bg-slate-400"
                }`}
              />
              {statusText}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <div className="relative">
            <Search
              className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-[#7C859B]"
              aria-hidden="true"
            />
            <input
              aria-label="筛选日志"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="筛选日志..."
              className="h-7 w-36 rounded-md border border-[#242B3D] bg-[#121621] pl-7 pr-6 font-mono text-[11px] text-[#E5E7EB] placeholder:text-[#6E778D] focus:border-indigo-400/60 focus:outline-none sm:w-44"
            />
            {filter && (
              <button
                type="button"
                aria-label="清除日志筛选"
                onClick={() => setFilter("")}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-[#7C859B] hover:text-[#E5E7EB]"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={() => setFollow((v) => !v)}
            title={follow ? "暂停自动滚动" : "恢复自动滚动到底部"}
            className={`inline-flex h-7 items-center gap-1 rounded-md border px-2 text-[11px] font-medium transition-colors ${
              follow
                ? "border-indigo-400/35 bg-indigo-500/15 text-indigo-300"
                : "border-[#242B3D] bg-[#121621] text-[#9CA3B4] hover:text-[#E5E7EB]"
            }`}
          >
            <ArrowDownToLine className="h-3 w-3" aria-hidden="true" />
            <span className="hidden sm:inline">{follow ? "跟随" : "已暂停"}</span>
          </button>

          <button
            type="button"
            onClick={handleCopy}
            title="复制当前日志"
            className="inline-flex h-7 items-center gap-1 rounded-md border border-[#242B3D] bg-[#121621] px-2 text-[11px] text-[#9CA3B4] transition-colors hover:text-[#E5E7EB]"
          >
            {copied ? (
              <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
            ) : (
              <Copy className="h-3 w-3" aria-hidden="true" />
            )}
            <span className="hidden sm:inline">{copied ? "已复制" : "复制"}</span>
          </button>
        </div>
      </div>

      {/* Scrollable Log Content */}
      <div
        ref={scrollRef}
        tabIndex={0}
        aria-label="终端日志"
        className="min-h-[260px] max-h-[420px] overflow-auto px-2 py-2.5 font-mono text-[12px] leading-[1.65]"
      >
        {filtered.length > 0 ? (
          <div className="min-w-max">
            {filtered.map(({ line, idx }) => {
              const seqMatch = line.match(/^(\[\d+\])\s*(.*)$/);
              return (
                <div
                  key={idx}
                  className="flex gap-3 rounded px-2 py-0.5 hover:bg-white/[0.03]"
                >
                  <span className="w-7 shrink-0 select-none text-right text-[#4E576B] tabular-nums">
                    {idx + 1}
                  </span>
                  <span className={`whitespace-pre ${classifyLogLine(line)}`}>
                    {seqMatch ? (
                      <>
                        <span className="mr-2 text-[#6B7690] tabular-nums">
                          {seqMatch[1]}
                        </span>
                        {seqMatch[2]}
                      </>
                    ) : (
                      line
                    )}
                  </span>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="flex h-48 items-center justify-center text-xs text-[#6E778D]">
            暂无匹配日志
          </div>
        )}
      </div>

      {/* Footer Controls */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#1A202D] bg-[#0C0F16] px-3 py-2 text-[11px] text-[#7C859B]">
        <span className="font-mono tabular-nums">
          显示 {filtered.length} / {lines.length} 行
        </span>
        {footer && <div className="flex items-center gap-2">{footer}</div>}
      </div>
    </div>
  );
}

interface ParsedDiffRow {
  type: "meta" | "hunk" | "added" | "removed" | "context";
  oldLine: string;
  newLine: string;
  marker: string;
  content: string;
}

function parseDiff(diff: string): {
  fileName: string;
  addedCount: number;
  removedCount: number;
  rows: ParsedDiffRow[];
} {
  if (!diff.trim()) {
    return { fileName: "无变更", addedCount: 0, removedCount: 0, rows: [] };
  }
  const rawLines = diff.split(/\r?\n/);
  let fileName = "workspace.patch";
  let oldFileName = fileName;
  const fileNames = new Set<string>();
  let oldNum = 1;
  let newNum = 1;
  let addedCount = 0;
  let removedCount = 0;
  const rows: ParsedDiffRow[] = [];

  for (const line of rawLines) {
    if (!line) continue;
    if (/^(diff --git |index |new file mode |deleted file mode |old mode |new mode |similarity index |rename from |rename to |Binary files |GIT binary patch|\\ No newline)/.test(line)) {
      rows.push({ type: "meta", oldLine: "", newLine: "", marker: "", content: line });
      continue;
    }
    if (line.startsWith("+++ ")) {
      fileName = line.replace(/^\+\+\+\s+(b\/)?/, "").trim() || fileName;
      if (fileName === "/dev/null") fileName = oldFileName;
      fileNames.add(fileName);
      rows.push({
        type: "meta",
        oldLine: "",
        newLine: "",
        marker: "",
        content: line,
      });
      continue;
    }
    if (line.startsWith("--- ")) {
      oldFileName = line.replace(/^---\s+(a\/)?/, "").trim();
      oldNum = 1;
      newNum = 1;
      rows.push({
        type: "meta",
        oldLine: "",
        newLine: "",
        marker: "",
        content: line,
      });
      continue;
    }
    if (line.startsWith("@@")) {
      const m = line.match(/@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@/);
      if (m) {
        oldNum = Number(m[1]);
        newNum = Number(m[2]);
      }
      rows.push({
        type: "hunk",
        oldLine: "···",
        newLine: "···",
        marker: "",
        content: line,
      });
      continue;
    }
    if (line.startsWith("+")) {
      addedCount += 1;
      rows.push({
        type: "added",
        oldLine: "",
        newLine: String(newNum++),
        marker: "+",
        content: line.slice(1),
      });
    } else if (line.startsWith("-")) {
      removedCount += 1;
      rows.push({
        type: "removed",
        oldLine: String(oldNum++),
        newLine: "",
        marker: "-",
        content: line.slice(1),
      });
    } else {
      rows.push({
        type: "context",
        oldLine: String(oldNum++),
        newLine: String(newNum++),
        marker: " ",
        content: line.startsWith(" ") ? line.slice(1) : line,
      });
    }
  }
  return { fileName: fileNames.size > 1 ? `${fileNames.size} 个文件` : fileName, addedCount, removedCount, rows };
}

export function CodeDiffViewer({ diff }: { diff: string }) {
  const [copied, setCopied] = useState(false);
  const parsed = useMemo(() => parseDiff(diff), [diff]);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(diff);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="flex flex-col overflow-hidden rounded-xl border border-[#1F2533] bg-[#0B0E15]">
      <div className="flex items-center justify-between gap-2 border-b border-[#1A202D] bg-[#0F131C] px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <FileCode2
            className="h-3.5 w-3.5 shrink-0 text-indigo-400"
            aria-hidden="true"
          />
          <span className="truncate font-mono text-xs font-medium text-[#E5E7EB]">
            {parsed.fileName}
          </span>
          <span className="rounded bg-emerald-500/12 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300 tabular-nums">
            +{parsed.addedCount}
          </span>
          <span className="rounded bg-rose-500/12 px-1.5 py-0.5 font-mono text-[10px] font-medium text-rose-300 tabular-nums">
            -{parsed.removedCount}
          </span>
        </div>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex h-7 items-center gap-1 rounded-md border border-[#242B3D] bg-[#141925] px-2 text-[11px] text-[#9CA3B4] transition-colors hover:text-[#E5E7EB]"
        >
          {copied ? (
            <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
          ) : (
            <Copy className="h-3 w-3" aria-hidden="true" />
          )}
          <span>{copied ? "已复制" : "复制补丁"}</span>
        </button>
      </div>

      <div
        tabIndex={0}
        aria-label="Unified Diff"
        className="min-h-[210px] max-h-[380px] overflow-auto font-mono text-[12px] leading-[1.65]"
      >
        {parsed.rows.length > 0 ? (
          <table className="w-full border-collapse">
            <tbody>
              {parsed.rows.map((row, idx) => {
                const rowClass =
                  row.type === "added"
                    ? "bg-emerald-500/10 text-emerald-200"
                    : row.type === "removed"
                      ? "bg-rose-500/10 text-rose-200"
                      : row.type === "hunk"
                        ? "bg-indigo-500/10 text-indigo-300"
                        : row.type === "meta"
                          ? "bg-[#0D1119] text-[#6E778D]"
                          : "text-[#C5CEDF]";
                const markerClass =
                  row.type === "added"
                    ? "text-emerald-400"
                    : row.type === "removed"
                      ? "text-rose-400"
                      : "text-[#586278]";
                return (
                  <tr key={idx} className={rowClass}>
                    <td className="w-9 select-none border-r border-[#1B2230] px-2 py-0.5 text-right text-[11px] text-[#555F75] tabular-nums">
                      {row.oldLine}
                    </td>
                    <td className="w-9 select-none border-r border-[#1B2230] px-2 py-0.5 text-right text-[11px] text-[#555F75] tabular-nums">
                      {row.newLine}
                    </td>
                    <td
                      className={`w-5 select-none px-1.5 py-0.5 text-center font-semibold ${markerClass}`}
                    >
                      {row.marker}
                    </td>
                    <td className="whitespace-pre py-0.5 pr-4">{row.content || " "}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <div className="flex h-48 items-center justify-center text-xs text-[#6E778D]">
            暂无文件改动
          </div>
        )}
      </div>
    </div>
  );
}
