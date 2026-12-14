import { isMock } from "./api/client";
import { ModelPanel } from "./ModelPanel";
import { BudgetPanel } from "./BudgetPanel";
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
          {isMock ? "MSW 演示 · 仅使用测试数据，请勿输入真实密钥。刷新页面后重置。" : "管理本地沙箱与模型连接。设置接口尚未接入，当前无法操作。"}
        </p>
      </header>

      <SandboxPanel />

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <ModelPanel role="research" />
        <ModelPanel role="execution" />
      </div>
      <BudgetPanel />
    </div>
  );
}
