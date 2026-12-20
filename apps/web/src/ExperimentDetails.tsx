import type { Schema } from "./api/contracts";
import { experimentSourceLabels, formatMemory } from "./display";

export function ExperimentDetails({ plan }: {
  plan: Pick<Schema["PlanDraft"], "environment_spec" | "execution_scope">;
}) {
  const { environment_spec: env, execution_scope: scope } = plan;
  const policy = scope.experiment;
  if (!policy) return null;
  const domestic = policy.version === 3;
  const hosts = {
    pypi: domestic ? "pypi.tuna.tsinghua.edu.cn" : "pypi.org、files.pythonhosted.org",
    "debian-bookworm": domestic ? "mirrors.tuna.tsinghua.edu.cn" : "deb.debian.org",
  };
  return <div className="space-y-1 rounded-lg border border-border bg-canvas/40 px-3 py-2 text-xs leading-5">
    {policy.sources.length ? <p className="text-amber-200">
      允许联网安装依赖，发送包名和版本时无需逐次确认。
    </p> : <p>仅可使用本地依赖，禁止联网下载。</p>}
    <p>容器内 root 可{scope.writable_paths.length ? "改写授权文件、" : ""}增删依赖、调整配置。</p>
    <p>独立验证与回放均断网，不挂载宿主目录和凭据。</p>
    <details className="space-y-1 text-ink-secondary">
      <summary className="cursor-pointer text-indigo-200 hover:text-ink">查看完整环境与下载限制</summary>
      <p>基础镜像 · {env.base_image}</p>
      {env.python_version && <p>解释器 · Python {env.python_version}</p>}
      <p>依赖 · {env.dependencies.join("、") || "无需额外安装"}</p>
      <p>固定依赖 · {env.fixed_dependencies?.join("、") || "未指定"}</p>
      <p>可配置变量 · {policy.variables.join("、") || "无"}</p>
      <p>镜像拉取 · {scope.setup_network_hosts.join("、") || "仅本机镜像"}</p>
      {policy.sources.map(source => <p key={source}>
        {experimentSourceLabels[source]} · {hosts[source]}
      </p>)}
      {!!policy.sources.length && <p>下载上限 · {policy.max_requests} 次，{formatMemory(policy.max_bytes)}，{policy.max_seconds} 秒</p>}
    </details>
  </div>;
}
