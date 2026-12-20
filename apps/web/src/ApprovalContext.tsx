import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { experimentSourceLabels, formatMemory, formatUnits } from "./display";
import { budgetFields } from "./BudgetFields";
import { ReportFile } from "./ReportFile";

type Item = Schema["Approval"];
type Limits = Schema["BudgetLimits"];

function ScopeChange({ item }: { item: Item }) {
  const ref = item.package_version;
  const history = useQuery({
    queryKey: ["research-versions", item.task_id, item.revision],
    queryFn: () => api.researchVersions(item.task_id),
    enabled: !!ref,
    retry: false,
  });
  const original = history.data?.packages.find(({ package: pkg }) =>
    pkg.task_id === item.task_id && pkg.package_id === ref?.object_id &&
    pkg.version === ref.version && pkg.content_hash === ref.content_hash)?.package.execution_scope;
  return <div className="space-y-2 rounded-lg bg-canvas p-3">
    <h4 className="font-medium">执行权限对照</h4>
    {item.requested_scope?.experiment && <div>
      <p>容器内 root · {item.requested_scope.experiment.sources.map(source => experimentSourceLabels[source]).join("、") || "离线"}</p>
      <p>申请下载上限 · {item.requested_scope.experiment.max_requests} 次，
        {formatMemory(item.requested_scope.experiment.max_bytes)}，{item.requested_scope.experiment.max_seconds} 秒</p>
      {original?.experiment && <p className="text-ink-secondary">原上限 · {original.experiment.max_requests} 次，
        {formatMemory(original.experiment.max_bytes)}，{original.experiment.max_seconds} 秒</p>}
    </div>}
    {!original && <p className="text-amber-200">{!ref ? "尚无冻结资料包" :
      history.isPending ? "正在读取原授权…" : "无法核对该版本的原授权"}</p>}
    {([["writable_paths", "可写路径"], ["setup_network_hosts", "安装阶段可访问的主机"]] as const)
      .map(([key, label]) => {
        const current = original?.[key];
        const requested = item.requested_scope![key];
        return <div key={key}>
          <p>{label}</p>
          {current && <p className="text-ink-secondary">原授权 · {current.join("、") || "无"}</p>}
          <p>本次申请 · {requested.join("、") || "无"}</p>
          {current && requested.filter(x => !current.includes(x)).map(x =>
            <p className="text-amber-200" key={x}>新增 · {x}</p>)}
          {current?.filter(x => !requested.includes(x)).map(x =>
            <p className="text-rose-200" key={x}>移除 · {x}</p>)}
        </div>;
      })}
  </div>;
}

function BudgetChange({ item, pending }: { item: Item; pending: boolean }) {
  const ledger = useQuery({
    queryKey: ["budget", item.task_id, undefined, item.revision],
    queryFn: ({ signal }) => api.budget(item.task_id, undefined, signal),
    enabled: pending && (!item.current_budget || item.source === "budget_exhausted"),
    retry: false,
  });
  const current = item.current_budget ?? (pending ? ledger.data?.limits : undefined);
  const proposed = item.approved_limits ?? item.requested_budget;
  function amountText(value: number, key: keyof Limits, places: number) {
    return key === "max_record_bytes" ? (value / 2 ** 20).toLocaleString("zh-CN", { maximumFractionDigits: 3 })
      : formatUnits(value, places);
  }
  function display(limits: Limits | undefined, key: keyof Limits, places: number) {
    if (!limits) return "未知";
    const value = limits[key];
    return value == null ? "未设" : amountText(value, key, places);
  }
  return <div className="space-y-1">
    <table className="w-full text-right tabular-nums">
      <thead><tr className="text-ink-secondary">
        <th className="text-left">任务预算</th><th>原上限</th>
        {proposed && <th>{item.approved_limits ? "批准上限" : "申请上限"}</th>}
        {pending && ledger.data && <th>已结算</th>}
      </tr></thead>
      <tbody>{budgetFields.map(([key, label, places]) => {
        const amount = key === "sandbox_ttl_ms" ? null : key.slice(4) as keyof Schema["Amounts"];
        const used = amount && ledger.data?.used[amount];
        const depleted = pending && amount && ledger.data?.exhausted.includes(amount);
        return <tr key={key} className="border-t border-border">
          <td className={"py-1 text-left " + (depleted ? "text-amber-200" : "")}>{label}{depleted && " · 耗尽"}</td>
          <td>{display(current, key, places)}</td>
          {proposed && <td className={current && (current[key] ?? null) !== (proposed[key] ?? null) ? "text-amber-200" : ""}>
            {display(proposed, key, places)}
          </td>}
          {pending && ledger.data && <td>{!amount ? "—" :
            used == null ? "未知" : amountText(used, key, places)}</td>}
        </tr>;
      })}</tbody>
    </table>
    {ledger.isError && <p className="text-amber-200">当前账单读取失败，请在任务预算中核对。</p>}
  </div>;
}

export function ApprovalContext({ item, pending }: { item: Item; pending: boolean }) {
  return <>
    <div className="space-y-1 text-ink-secondary">
      <p>{new Date(item.created_at).toLocaleString()}
        {item.expires_at != null && " · 截止 " + new Date(item.expires_at).toLocaleString()}</p>
      {([["目标", item.goal_version], ["资料包", item.package_version]] as const).map(([name, ref]) =>
        ref && <span key={name} className="mr-4 inline-block">{name} v{ref.version} · 已冻结</span>)}
    </div>
    {item.requested_scope && <ScopeChange item={item} />}
    {!item.request_budget && !item.offer && (item.requested_budget || item.approved_limits || item.source === "budget_exhausted") &&
      <BudgetChange item={item} pending={pending} />}
    {item.artifacts.map((file, index) =>
      <ReportFile key={file.artifact_id} taskId={item.task_id} file={file} name={"现场证据 " + (index + 1)} />)}
    {pending && item.source === "sandbox_operation" && <p>仅允许本次请求，不改变已授权的范围或预算。</p>}
    {pending && item.source === "plan_change" && <p>换版只生成新草稿。请重新审阅并确认实际权限与预算。</p>}
    {pending && item.source === "recovery_uncertain" && <p>重试将从已确认版本重新开始本阶段并消耗预算。放弃将终止任务。</p>}
  </>;
}
