import type { Schema } from "./api/contracts";
import { formatFileSize } from "./display";

export function FileDetails({ file, name }: { file: Schema["ArtifactRef"]; name: string }) {
  return (
    <details className="min-w-0 text-xs text-ink-secondary tabular-nums open:basis-full">
      <summary className="cursor-pointer hover:text-ink" title="查看校验信息">
        {formatFileSize(file.size_bytes)}
        <span className="sr-only">，查看{name}的校验信息</span>
      </summary>
      <p className="mt-1 break-all font-mono">{file.size_bytes} B · SHA-256 {file.sha256}</p>
    </details>
  );
}
