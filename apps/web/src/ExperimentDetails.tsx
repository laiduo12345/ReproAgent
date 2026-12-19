import type { Schema } from "./api/contracts";
import { formatMemory } from "./display";

export function ExperimentDetails({ plan }: {
  plan: Pick<Schema["PlanDraft"], "environment_spec" | "execution_scope">;
}) {
  const { environment_spec: env, execution_scope: scope } = plan;
  const policy = scope.experiment;
  if (!policy) return null;
  const domestic = policy.version === 3;
  const sources = policy.sources.map(source => source === "pypi"
    ? "PyPI 预编译 wheel（" + (domestic ? "pypi.tuna.tsinghua.edu.cn" : "pypi.org、files.pythonhosted.org") + "）"
    : "Debian 签名包（" + (domestic ? "mirrors.tuna.tsinghua.edu.cn" : "deb.debian.org") + "）");
  return <div className="space-y-1 rounded-md border border-border p-3 text-sm">
    <p className="font-medium">实验容器内使用 root，可{scope.writable_paths.length ? "修改授权文件、" : ""}安装或卸载依赖、调整容器配置</p>
    <p>解释器 · Python {env.python_version || env.base_image}</p>
    <p>固定依赖 · {env.fixed_dependencies?.join("、") || "未指定"}</p>
    <p>可配置变量 · {policy.variables.join("、") || "无"}</p>
    <p>镜像拉取 · {scope.setup_network_hosts.join("、") || "仅本机镜像"}</p>
    {sources.length ? <>
      <p>依赖来源 · {sources.join("、")}</p>
      <p>下载上限 · {policy.max_requests} 次，{formatMemory(policy.max_bytes)}，{policy.max_seconds} 秒</p>
      <p className="text-amber-200">安装时会向上述仓库发送包名和版本，无需逐次确认。</p>
    </> : <p>仅可使用本地依赖，禁止联网下载。</p>}
    <p className="text-ink-secondary">宿主目录和凭据不挂载。独立验证与回放均断网。</p>
  </div>;
}
