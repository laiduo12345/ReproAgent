import { useQuery } from "@tanstack/react-query";
import { experimentSourceLabels, formatCPU, formatMemory, ruleModeLabels } from "./display";
import { useState } from "react";
import { artifactUrl, fetchOk } from "./api/client";
import type { Schema } from "./api/contracts";

type Plan = Schema["PlanDraft"];
type VersionHistory = Schema["ResearchVersions"];

export function comparisonPlan(history?: VersionHistory | null): Plan | undefined {
  const latest = history?.drafts[0];
  if (!latest) return;
  if (latest.source_run_id) {
    const pkg = history?.packages.find(p => p.run_ids.includes(latest.source_run_id!) &&
      p.package.version === latest.base_version)?.package;
    if (pkg) return { ...pkg, reference: {
      object_id: pkg.package_id, version: pkg.version, content_hash: pkg.content_hash,
    }};
  }
  if (latest.base_version) return history?.drafts.find(d => d.draft.reference.version === latest.base_version)?.draft;
  return history?.drafts[1]?.draft;
}

function inputLabel(item: Schema["PublicInput"]) {
  return item.target + " · " + (item.commit?.slice(0, 12) || (item.source === "processed" ? "断网处理" : item.source));
}

function fields(plan: Plan, previous?: Plan) {
  const env = plan.environment_spec;
  const scope = plan.execution_scope;
  const oracle = plan.verification_oracle;
  const oldInputs = new Map(previous?.verification_oracle.public_inputs?.map(item => [item.target, item]));
  return {
    "镜像与 Python": [env.base_image, env.python_version].filter(Boolean).join(" · "),
    "资源上限": formatCPU(env.cpu_millicores) + " 核 · 内存 " + formatMemory(env.memory_bytes) +
      " · 磁盘 " + (env.disk_bytes == null ? "历史未记录" : formatMemory(env.disk_bytes)),
    "依赖版本": env.dependencies.join("\n"),
    "固定依赖": env.fixed_dependencies?.join("\n") || "",
    "实验身份": scope.experiment ? "容器内 root" : "普通用户",
    "实验依赖源": scope.experiment?.sources.map(source => experimentSourceLabels[source]).join("、") || "离线",
    "可配置变量": scope.experiment?.variables.join("、") || "无",
    "下载上限": scope.experiment ? [scope.experiment.max_requests + " 次",
      formatMemory(scope.experiment.max_bytes), scope.experiment.max_seconds + " 秒"].join(" · ") : "",
    "公开材料": oracle.public_inputs?.map(item => {
      const old = oldInputs.get(item.target);
      const label = inputLabel(item);
      return old && inputLabel(old) === label && old.archive.sha256 !== item.archive.sha256
        ? label + " · 内容已更新" : label;
    }).join("\n") || "",
    "复现命令": plan.reproduction_steps.join("\n"),
    "可写路径": scope.writable_paths.join("\n"),
    "环境准备联网主机": scope.setup_network_hosts.join("\n"),
    "故障断言": oracle.failure_assertions.join("\n"),
    "验收断言": oracle.rules?.length ? oracle.rules.map(r => [ruleModeLabels[r.mode], r.input, r.basis].join(" · ")).join("\n")
      : oracle.acceptance_assertions.join("\n"),
    "回归断言": oracle.regression_assertions.join("\n"),

  };
}

function changedScript(plan: Plan, other: Plan) {
  // Oracle bundles sort by path. Exclude the manifest and unchanged frozen inputs.
  return plan.verification_oracle.files.find(file => file.path.endsWith(".py") &&
    !other.verification_oracle.files.some(old => old.path === file.path && old.artifact.sha256 === file.artifact.sha256));
}

function ScriptComparison({id, before, after}: {id: string; before: Plan; after: Plan}) {
  const [open, setOpen] = useState(false);
  const files = [changedScript(before, after), changedScript(after, before)];
  const scripts = useQuery({
    queryKey: ["review-scripts", id, ...files.map(f => f?.artifact.artifact_id)],
    enabled: open, retry: false,
    queryFn: ({signal}) => Promise.all(files.map(async f => {
      if (!f) return [];
      const response = await fetchOk(artifactUrl(id, f.artifact.artifact_id), {signal});
      return (await response.text()).split("\n");
    })),
  });
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">验证脚本内容已变更 · 展开对照</summary>
    {scripts.isError && <p role="alert">无法读取验证脚本，请重新加载后再确认。</p>}
    {scripts.isFetching && <p>正在读取脚本…</p>}
    {scripts.data?.map((lines, i) => <div key={i} className="mt-2">
      <p>v{[before, after][i].reference.version} · {files[i]?.path}</p>
      <pre className="max-h-72 overflow-auto whitespace-pre bg-black/20 p-2 text-ink-secondary">
        {lines.map((line, j) => <span key={j} className={scripts.data[1-i][j] === line ? "" :
          i ? "bg-emerald-500/15 text-emerald-200" : "bg-rose-500/15 text-rose-200"}>{line}{"\n"}</span>)}
      </pre>
    </div>)}
  </details>;
}

export function PlanChanges({id, before, plan}: {id: string; before?: Plan; plan: Plan}) {
  if (!before) return null;
  const prior = fields(before);
  const changes = Object.entries(fields(plan, before)).filter(([key, value]) => prior[key as keyof typeof prior] !== value);
  const script = changedScript(before, plan) || changedScript(plan, before);
  const removed = before.candidates.filter(c => !plan.candidates.some(n => n.candidate_id === c.candidate_id));
  if (!changes.length && !script && !removed.length) return null;
  return <section className="space-y-2 rounded-lg border border-amber-400/30 bg-amber-400/5 p-3 text-xs leading-5 text-amber-200">
    <h3 className="font-semibold">方案变更 · v{before.reference.version} → v{plan.reference.version}</h3>
    {removed.length > 0 && <p>已移除候选 · {removed.map(c => c.title).join("、")}</p>}
    {changes.map(([name, value]) => <div key={name} className="whitespace-pre-wrap break-all">
      <h4>{name}</h4>
      <del className="block text-rose-200">{prior[name as keyof typeof prior] || "无"}</del>
      <ins className="block text-emerald-200 no-underline">{value || "无"}</ins>
    </div>)}
    {script && <ScriptComparison id={id} before={before} after={plan}/>}
  </section>;
}
