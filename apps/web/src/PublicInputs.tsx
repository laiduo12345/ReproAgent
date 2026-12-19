import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { Schema } from "./api/contracts";
import { api } from "./api/client";
import { formatFileSize } from "./display";

type InputRequest = Schema["InputRequest"];
const labels: Record<string, string> = {
  checking: "正在检查", fetching: "下载中", processing: "处理中", validating: "正在校验",
  ready: "已保存", cancelled: "已取消", failed: "获取失败",
};
const pending = (row: InputRequest) => !["ready", "failed", "cancelled"].includes(row.status);

export function InputActivity({ id, requests }: { id: string; requests?: InputRequest[] | null }) {
  const client = useQueryClient();
  const cancel = useMutation({
    mutationFn: (key: string) => api.cancelInput(id, key),
    onSettled: () => client.invalidateQueries({queryKey: ["research-versions", id]}),
  });
  if (!requests?.length) return null;
  const current = requests.find(pending);
  return <details className="max-h-44 overflow-auto border-b border-border px-5 py-2 text-xs text-ink-secondary">
    <summary className="cursor-pointer break-all text-indigo-200">
      公开材料 · {current ? [current.target, labels[current.status], formatFileSize(current.transferred)].join(" · ")
        : requests.length + " 条记录"}
    </summary>
    {requests.map(row => <div key={row.key} className="my-2 space-y-1 break-all">
      <p className="font-medium text-ink">{row.target} · {labels[row.status]} · 已传输 {formatFileSize(row.transferred)}
        {pending(row) && <button className="ml-3 text-indigo-200" disabled={cancel.isPending}
          onClick={() => cancel.mutate(row.key)}>取消获取</button>}
      </p>
      <p>{row.source === "processed" ? "断网处理" : row.source} · {row.purpose}</p>
      <p>{row.unpacked_bytes != null && "文件共 " + formatFileSize(row.unpacked_bytes) + " · "}
        {row.disk_available != null && "开始时可用 " + formatFileSize(row.disk_available) + " · "}
        {(row.elapsed_ms / 1000).toFixed(1)} 秒</p>
      {row.sha256 && <p>快照 SHA-256 {row.sha256}</p>}
      {row.commit && <p>Git commit {row.commit}</p>}
      {row.error && <p className="text-amber-200">{row.error}</p>}
    </div>)}
    {cancel.error && <p role="alert">{cancel.error.message}</p>}
  </details>;
}

export function FrozenInputs({ oracle }: {oracle: Schema["PlanDraft"]["verification_oracle"]}) {
  if (!oracle.public_inputs?.length) return null;
  return <section className="my-3 space-y-2 text-xs leading-5 text-ink-secondary">
    <h4 className="font-semibold text-ink">已选实验材料</h4>
    <p>如执行时缺少公开材料，Agent 可在剩余预算内补齐并重建基线。原候选与验收判据保持不变。</p>
    {oracle.public_inputs.map(item => <details key={item.archive.artifact_id} className="break-all">
      <summary className="cursor-pointer text-indigo-200">
        {item.target} · {item.file_count} 个文件 · {formatFileSize(item.unpacked_bytes)}
        {item.commit && " · " + item.commit.slice(0, 12)}
      </summary>
      <p>{item.purpose}</p>
      <p>{item.source === "processed" ? "断网处理" : item.source}</p>
      {item.commit && <p>Git commit {item.commit}</p>}
      <p>快照 SHA-256 {item.archive.sha256}</p>
      {item.recipe && <p>处理记录 SHA-256 {item.recipe.sha256}</p>}
    </details>)}
  </section>;
}
