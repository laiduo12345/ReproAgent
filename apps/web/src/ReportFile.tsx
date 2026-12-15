import { createContext, useContext, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, FileText } from "lucide-react";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { readArtifactText } from "./api/artifacts";
import { CodeDiffViewer } from "./CodeDiffViewer";
import { Button, ErrorNotice } from "./components";

type Artifact = Schema["ArtifactRef"];

export const ArchivedFiles = createContext<Schema["ArchivedArtifact"][]>([]);
const unavailableReasons = {
  missing: "文件缺失，可能已过期清理",
  mismatch: "文件与归档元数据不一致",
  unreadable: "文件不可读取",
};

export function ArchiveNotice({ run, oracle }: { run: Schema["RunDetail"]; oracle?: Schema["VerificationOracle"] }) {
  const missing = run.artifacts.filter(file => !file.available);
  if (!missing.length) return null;
  function label(id: string) {
    if (id === run.report?.artifact_id) return "原始报告";
    if (id === run.reproduction_package?.artifact_id) return "复现包";
    const input = oracle?.files.find(file => file.artifact.artifact_id === id);
    if (input) return input.path;
    const patch = run.attempts.find(item => item.attempt.patch?.artifact_id === id);
    return patch ? patch.attempt.candidate_id + " 的补丁" : "运行工件";
  }
  return <details className="mt-2 text-amber-200">
    <summary className="cursor-pointer">{missing.length} 个工件暂不可用，已保留归档摘要</summary>
    {missing.map(file => <div key={file.artifact_id} className="mt-2">
      <p>{label(file.artifact_id)} · {unavailableReasons[file.unavailable_reason ?? "unreadable"]} · {file.size_bytes} B</p>
      <p className="font-mono text-ink-secondary">{file.artifact_id} · SHA-256 {file.sha256}</p>
    </div>)}
  </details>;
}

export function ReportFile({ taskId, file, name, packageRun, patch }: {
  taskId: string;
  file: Artifact;
  name: string;
  packageRun?: string;
  patch?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const archived = useContext(ArchivedFiles).find(item => item.artifact_id === file.artifact_id);
  const unavailable = archived && (!archived.available || archived.sha256 !== file.sha256 || archived.size_bytes !== file.size_bytes);
  const preview = useQuery({
    queryKey: ["artifact-text", taskId, file.artifact_id, file.sha256],
    queryFn: ({ signal }) => readArtifactText(taskId, file, signal),
    enabled: open && !unavailable,
    retry: false,
  });
  const download = useMutation({
    mutationFn: () => packageRun
      ? api.downloadPackage(taskId, packageRun)
      : api.downloadArtifact(taskId, file.artifact_id),
    retry: false,
  });

  return (
    <div className="min-w-0 space-y-2 py-2.5 text-xs first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex min-w-0 flex-1 items-center gap-1.5 font-medium text-ink">
          <FileText className="size-3.5 shrink-0 text-ink-muted" />{name}
        </span>
        {unavailable ? <span className="text-amber-200">
          {unavailableReasons[archived.unavailable_reason ?? "mismatch"]} · 仅保留元数据
        </span> : <>
          {!packageRun && (
            <Button size="sm" variant="ghost" aria-expanded={open}
              aria-label={(open ? "收起" : "预览") + name} onClick={() => setOpen(!open)}>
              {open ? "收起" : "预览"}
            </Button>
          )}
          <Button size="sm" variant={packageRun ? "primary" : "secondary"}
            aria-label={"下载" + name} disabled={download.isPending} onClick={() => download.mutate()}>
            <Download className="size-3.5" />
            {download.isPending ? "下载中…" : packageRun ? "下载 ZIP" : "下载"}
          </Button>
        </>}
      </div>
      <details className="text-[11px] text-ink-secondary">
        <summary className="cursor-pointer hover:text-ink">
          {file.size_bytes.toLocaleString()} B · SHA-256 {file.sha256.slice(0, 10)}…
        </summary>
        <div className="mt-1 break-all font-mono">ID {file.artifact_id}<br />SHA-256 {file.sha256}</div>
      </details>
      {!unavailable && download.isError && (
        <ErrorNotice message={name + "下载失败。" + download.error.message}
          retry={() => download.mutate()} />
      )}
      {!unavailable && open && (preview.isError ? (
        <ErrorNotice message={preview.error.message} retry={() => void preview.refetch()} />
      ) : preview.isPending ? (
        <p className="text-ink-muted">正在校验文件…</p>
      ) : (
        <div className="max-h-80 overflow-auto rounded-lg border border-border-strong bg-black/20">
          {patch ? <CodeDiffViewer diff={preview.data} /> : (
            <pre className="whitespace-pre-wrap p-3 text-[11px] leading-relaxed text-ink-secondary">
              {preview.data || "文件为空"}
            </pre>
          )}
        </div>
      ))}
    </div>
  );
}

export function FileList({ taskId, files, name }: { taskId: string; files: Artifact[]; name: string }) {
  return files.map((file, index) => (
    <ReportFile key={file.artifact_id + index} taskId={taskId}
      file={file} name={files.length > 1 ? name + " " + (index + 1) : name} />
  ));
}
