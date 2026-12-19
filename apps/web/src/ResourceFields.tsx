import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Cpu, HardDrive, MemoryStick } from "lucide-react";
import type { Schema } from "./api/contracts";
import { fetchOk } from "./api/client";
import { formatCPU, formatMemory, parseUnits } from "./display";

type Limits = Schema["ResourceLimits"];
const MiB = 2 ** 20;
const GiB = 2 ** 30;
const fields = [
  ["cpu_millicores", "CPU", Cpu], ["memory_bytes", "内存", MemoryStick], ["disk_bytes", "磁盘", HardDrive],
] as const;

export function readResources(form: FormData): Limits {
  const result = {} as Limits;
  for (const [key, label] of fields) {
    const text = String(form.get(key) ?? "").trim();
    const unit = form.get(key + "_unit");
    if (key !== "cpu_millicores" && unit !== "MiB" && unit !== "GiB") throw new Error(label + "请选择 MiB 或 GiB。");
    const factor = unit === "MiB" ? MiB : GiB;
    const value = key === "cpu_millicores" ? parseUnits(text, 3) :
      /^\d+(\.\d+)?$/.test(text) ? Number(text) * factor : NaN;
    if (!Number.isSafeInteger(value) || value <= 0) throw new Error(label + (key === "cpu_millicores"
      ? "请填写正数，最多三位小数。" : "请填写有效的正数，换算后须为整数个字节。"));
    if (key === "cpu_millicores" && (value < 10 || value > 1_000_000)) throw new Error("CPU 应在 0.01 到 1000 核之间。");
    if (key === "memory_bytes" && value < 6 * MiB) throw new Error("内存不能少于 6 MiB。");
    if (key === "disk_bytes" && value < MiB) throw new Error("磁盘不能少于 1 MiB。");
    result[key] = value;
  }
  return result;
}

export function sameLimits(a: Limits, b: Limits) {
  return fields.every(([key]) => a[key] === b[key]);
}

function Quantity({ name, label, initial }: {name: keyof Limits; label: string; initial: number}) {
  const cpu = name === "cpu_millicores";
  const [unit, setUnit] = useState(cpu ? "核" : initial < GiB ? "MiB" : "GiB");
  const [text, setText] = useState(cpu ? formatCPU(initial) : String(initial / (unit === "GiB" ? GiB : MiB)));
  return <div className="mt-1.5 flex h-9 min-w-0 items-center gap-1 rounded-lg border border-border-strong bg-canvas px-2 focus-within:border-indigo-400 focus-within:ring-2 focus-within:ring-indigo-400/10">
    <input name={name} aria-label={label} inputMode="decimal" value={text}
      className="w-full min-w-0 flex-1 bg-transparent text-sm font-medium tabular-nums text-ink focus-visible:outline-none"
      onChange={e => setText(e.currentTarget.value)} />
    {cpu ? <span className="pr-1 text-ink-secondary">核</span> :
      <select name={name + "_unit"} aria-label={label + "单位"} value={unit}
        className="max-w-[52px] shrink-0 cursor-pointer rounded bg-canvas text-xs text-ink-secondary hover:text-ink"
        onChange={e => {
          const next = e.currentTarget.value;
          if (text && Number.isFinite(Number(text))) setText(String(Number(text) * (next === "MiB" ? 1024 : 1 / 1024)));
          setUnit(next);
        }}>
        <option>MiB</option><option>GiB</option>
      </select>}
  </div>;
}

function useResourceCapacity() {
  return useQuery({
    queryKey:["resource-capacity"], retry:false, staleTime:30_000,
    queryFn:async ({signal}): Promise<Schema["Capacity"]> =>
      (await fetchOk("/api/resources/capabilities", {signal})).json(),
  });
}

export function DiskPolicy() {
  const { data } = useResourceCapacity();
  if (data?.layer_quota) return <>容器可写层支持强制限额，任务总占用接近上限时停止。</>;
  return <>{data?.layer_quota === false ? "磁盘监控" : "磁盘无法强制限额时将启用监控"}，接近上限时停止，采样间隔内可能短暂超额。</>;
}

export function ResourceFields({ limits, compact = false }: {limits: Limits; compact?: boolean}) {
  const { data: host } = useResourceCapacity();
  const cpu = host?.cpu_millicores;
  return <div className="@container/limits space-y-2 text-xs">
    <div className={compact
      ? "grid gap-2 @min-[316px]/limits:grid-cols-[.84fr_1.08fr_1.08fr]"
      : "grid gap-3 @min-[370px]/limits:grid-cols-3 sm:gap-4"}>
      {fields.map(([key,label,Icon]) => <div key={key} className="min-w-0">
        <div className="flex items-center gap-1.5 text-ink-secondary">
          {!compact && <Icon aria-hidden className="size-3.5 text-indigo-300" />}{label}
        </div>
        <Quantity name={key} label={label} initial={limits[key]} />
      </div>)}
    </div>
    {host && !compact && <p className="leading-5 text-ink-secondary">
      {cpu && host.memory_bytes ? "主机 " + formatCPU(cpu) + " 核 · " + formatMemory(host.memory_bytes) + " 内存 · " : ""}
      数据盘可用 {formatMemory(host.disk_free_bytes)}
    </p>}
  </div>;
}

export function ResourceSummary({limits}: {limits: Pick<Schema["EnvironmentSpec"], keyof Limits>}) {
  const { data: host } = useResourceCapacity();
  const over = host && fields.filter(([key]) => {
    const maximum = key === "disk_bytes" ? host.disk_total_bytes : host[key];
    return maximum != null && (limits[key] ?? 0) > maximum;
  }).map(([, label]) => label);
  return <>
    <dl className="grid grid-cols-3 gap-2 text-xs tabular-nums">
      {fields.map(([key, label]) => <div className="space-y-0.5" key={key}>
        <dt className="text-ink-secondary">{label}</dt>
        <dd className="break-words text-[13px] font-semibold text-ink">{key === "cpu_millicores"
          ? formatCPU(limits[key]) + " 核" : limits[key] == null ? "历史未记录" : formatMemory(limits[key])}</dd>
      </div>)}
    </dl>
    {!!over?.length && <p role="alert" className="leading-5 text-amber-200">
      {over.join("、")}额度超过当前主机容量，请在执行前调低额度。
    </p>}
  </>;
}
