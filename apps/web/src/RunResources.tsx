import { Cpu } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { formatCPU, formatMemory } from "./display";

export function resourceStop(code: string) {
  switch (code) {
    case "TaskDiskLimit": return "磁盘占用接近或达到上限，实验已停止。请增加磁盘额度或减少输入文件。";
    case "TaskMemoryLimit": return "容器内存不足，实验已停止。请提高内存额度。";
    case "DiskMonitorUnavailable": return "无法继续监控磁盘占用，实验已停止。请检查 Docker 状态。";
    default: return "实验因资源限制停止。";
  }
}

export function RunResourcePanel({data}: {data: Schema["RunResources"]}) {
  const rows = [
    ["CPU", formatCPU(data.cpu_millicores) + " 核", data.peak_cpu == null ? "—" : formatCPU(data.peak_cpu) + " 核"],
    ["内存", formatMemory(data.memory_bytes), formatMemory(data.peak_memory)],
    ["磁盘", formatMemory(data.disk_bytes), formatMemory(data.peak_disk)],
  ];
  const table = (
    <table className="w-full text-right tabular-nums">
      <thead className="text-ink-secondary"><tr><th className="text-left font-normal">资源</th>
        <th className="font-normal">采样峰值</th><th className="font-normal">确认上限</th></tr></thead>
      <tbody>{rows.map(([name,limit,peak]) => <tr key={name} className="border-b border-border last:border-0">
        <th className="py-2 text-left font-medium">{name}</th><td>{peak}</td><td>{limit}</td>
      </tr>)}</tbody>
    </table>
  );
  if (!data.stop) {
    return <details className="space-y-3 rounded-xl border border-border bg-surface p-3 text-xs">
      <summary className="cursor-pointer font-medium">
        运行资源
        <span className="ml-3 font-normal text-ink-secondary tabular-nums">
          {rows.every(([, , peak]) => peak === "—") ? "未记录峰值" : "采样峰值 · " + rows.map(([, , peak]) => peak).join(" / ")}
        </span>
      </summary>
      {table}
    </details>;
  }
  const diskStop = data.stop === "TaskDiskLimit" || data.stop === "DiskMonitorUnavailable";
  return <section aria-label="运行资源" className="space-y-3 rounded-xl border border-amber-400/30 bg-amber-400/5 p-4 text-xs">
    <h3 className="flex items-center gap-2 text-sm font-medium"><Cpu size={16} />运行资源</h3>
    <p role="alert" className="leading-5 text-amber-200">
      {resourceStop(data.stop)}
      {diskStop && data.disk_mode === "hard" && "本次使用容器磁盘强制限额。"}
      {diskStop && data.disk_mode === "monitor" && "本次通过监控磁盘占用执行限额。"}
    </p>
    {table}
  </section>;
}

export function FailedRunResources({id,run}: {id:string;run:string}) {
  const query = useQuery({queryKey:["resource-failure",id,run],
    queryFn:({signal})=>api.run(id,run,signal),retry:false});
  const data = query.data?.resources;
  return data?.stop ? <div className="border-b border-amber-400/25 bg-amber-400/5 px-4 py-3 text-sm text-amber-200" role="alert">
    {resourceStop(data.stop)}
  </div> : null;
}
