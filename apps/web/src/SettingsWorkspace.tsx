import { isMock } from "./api/client";
import { Link } from "react-router-dom";
import { Bot, ChevronRight } from "lucide-react";
import { BudgetPanel } from "./BudgetPanel";
import { AccessSettings } from "./InstanceSession";
import { SandboxPanel } from "./SandboxPanel";

export function SettingsWorkspace() {
  return (
    <div className="space-y-6">
      <header>
        <span className="font-mono text-[11px] uppercase tracking-wider text-indigo-400">
          Resources &amp; Models
        </span>
        <h1 className="mt-1 text-2xl font-semibold tracking-[-0.025em] text-[#F3F4F6]">
          资源与模型
        </h1>
        <p className="mt-1 text-[13px] text-[#8B94A8]">
          {isMock ? "MSW 演示 · 仅使用测试数据，请勿输入真实密钥。刷新页面后重置。" : "管理实例的沙箱与新任务设置。更改配置前，请核对角色和生效范围。"}
        </p>
      </header>

      <AccessSettings />
      <SandboxPanel />

      <Link to="/settings/models" className="flex items-center gap-3 rounded-xl border border-border bg-surface p-5 hover:border-border-strong hover:bg-elevated">
        <Bot className="size-5 shrink-0 text-accent-text" />
        <div className="flex-1">
          <h2 className="text-sm font-semibold text-ink">模型配置</h2>
          <p className="mt-1 text-xs text-ink-secondary">管理供应商、API Key 和研究、执行 Agent 的默认模型</p>
        </div>
        <ChevronRight className="size-4 text-ink-secondary" />
      </Link>
      <BudgetPanel />
    </div>
  );
}
