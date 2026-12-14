import { Bot, KeyRound, Lock } from "lucide-react";
import { isMock } from "./api/client";
import { Button, Panel } from "./components";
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
          {isMock ? "MSW 演示 · 仅模拟本地资源和模型操作，刷新页面后重置。" : "管理本地沙箱与模型连接。设置接口尚未接入，当前无法操作。"}
        </p>
      </header>

      <SandboxPanel />

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        {[
          {
            name: "Research Agent",
            desc: "负责问题澄清、外部资料检索与候选方案推导",
          },
          {
            name: "Execution Agent",
            desc: "负责隔离沙箱内的故障复现、补丁执行与日志采集",
          },
        ].map((agent) => (
          <Panel
            key={agent.name}
            title={agent.name}
            subtitle={agent.desc}
            accentBar
            icon={<Bot className="h-4 w-4" />}
            footer={
              <div className="flex items-center justify-end gap-2">
                <Button size="sm" disabled>
                  测试连接
                </Button>
                <Button variant="primary" size="sm" disabled>
                  保存配置 · M2
                </Button>
              </div>
            }
          >
            <div className="space-y-3.5">
              <label className="block space-y-1.5 text-xs">
                <span className="font-medium text-[#CBD5E1]">模型提供方</span>
                <input
                  disabled
                  placeholder="模型配置将在 M2 接入（如 OpenAI / Anthropic / 本地兼容接口）"
                  className="h-9 w-full rounded-lg border border-[#242B3D] bg-[#141925] px-3 text-xs text-[#E5E7EB] placeholder:text-[#687187]"
                />
              </label>

              <label className="block space-y-1.5 text-xs">
                <span className="inline-flex items-center gap-1.5 font-medium text-[#CBD5E1]">
                  <KeyRound className="h-3.5 w-3.5 text-[#7C859B]" />
                  API Key
                </span>
                <div className="relative">
                  <input
                    disabled
                    type="password"
                    placeholder="凭据仅由宿主机控制平面掩码保存"
                    autoComplete="off"
                    className="h-9 w-full rounded-lg border border-[#242B3D] bg-[#141925] px-3 pr-9 font-mono text-xs text-[#E5E7EB] placeholder:font-sans placeholder:text-[#687187]"
                  />
                  <Lock
                    className="pointer-events-none absolute right-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#687187]"
                    aria-hidden="true"
                  />
                </div>
              </label>
            </div>
          </Panel>
        ))}
      </div>

      <Panel
        title="新任务默认配额"
        subtitle="每次新建实验任务的默认安全上限（M2 开放保存）"
        footer={
          <div className="flex justify-end">
            <Button variant="primary" size="sm" disabled>
              保存默认值 · M2
            </Button>
          </div>
        }
      >
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          {[
            { label: "执行时限", value: "15 分钟" },
            { label: "沙箱保留期 (TTL)", value: "2 小时" },
            { label: "单任务 Token 上限", value: "12,000" },
          ].map((item) => (
            <label key={item.label} className="block space-y-1.5 text-xs">
              <span className="font-medium text-[#CBD5E1]">{item.label}</span>
              <input
                disabled
                value={item.value}
                className="h-9 w-full rounded-lg border border-[#242B3D] bg-[#141925] px-3 font-mono text-xs text-[#9CA3B4] tabular-nums"
              />
            </label>
          ))}
        </div>
      </Panel>
    </div>
  );
}
