import {
  type ButtonHTMLAttributes,
  type ReactNode,
} from "react";
import {
  AlertCircle,
  CheckCircle2,
  HelpCircle,
  Inbox,
  Lock,
  RefreshCw,
  Sparkles,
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
  research_followup: "待处理研究结果",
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
