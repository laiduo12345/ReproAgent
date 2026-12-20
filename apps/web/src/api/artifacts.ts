import { artifactUrl, fetchOk } from "./client";
import type { Schema } from "./contracts";

// Reject oversized references before fetching, and enforce the same limit while streaming.
export async function readArtifactText(
  id: string,
  artifact: Schema["ArtifactRef"],
  signal?: AbortSignal,
) {
  const limit = 2 * 1024 * 1024;
  if (artifact.size_bytes > limit) throw new Error("工件超过 2 MiB 预览上限，请下载查看。");
  const response = await fetchOk(artifactUrl(id, artifact.artifact_id), { signal });
  const reader = response.body?.getReader();
  if (!reader) throw new Error("工件响应没有内容。");
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const result = await reader.read();
      if (result.done) break;
      size += result.value.byteLength;
      if (size > limit || size > artifact.size_bytes) {
        await reader.cancel();
        throw new Error("工件内容超过预览上限或与引用大小不符。");
      }
      chunks.push(result.value);
    }
  } finally {
    reader.releaseLock();
  }
  if (size !== artifact.size_bytes) throw new Error("工件内容与引用大小不符。");
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  const hash = crypto.subtle ? new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))
    : (await import("@noble/hashes/sha2.js")).sha256(bytes);
  const digest = Array.from(hash)
    .map((value) => value.toString(16).padStart(2, "0"))
    .join("");
  if (digest !== artifact.sha256) throw new Error("工件内容与 SHA-256 引用不符。");
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}
