import type { Schema, TaskStatus } from "./contracts";
import type { DemoAction } from "./demo";

export const isMock = import.meta.env.VITE_API_MODE === "mock";

export class ApiRequestError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
  }
}

async function fetchOk(path: string, init?: RequestInit) {
  const response = await fetch(path, init);
  if (!response.ok) {
    const error: Schema["ApiError"] | Schema["HTTPValidationError"] | undefined =
      await response.json().catch(() => undefined);
    const detail = error?.detail;
    const message = detail && typeof detail === "object" && "message" in detail
      ? detail.message : undefined;
    throw new ApiRequestError(message || `请求失败（HTTP ${response.status}）`, response.status);
  }
  return response;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  return (await fetchOk(path, init)).json();
}

function post(body: unknown): RequestInit {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

const taskUrl = (id: string) => `/api/tasks/${encodeURIComponent(id)}`;
const runUrl = (id: string, runId: string) =>
  `${taskUrl(id)}/runs/${encodeURIComponent(runId)}`;

async function download(path: string, fallbackName: string) {
  const response = await fetchOk(path);
  const filename = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/i)?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename ?? fallbackName;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const api = {
  health: () => request<Schema["HealthResponse"]>("/api/health"),
  dashboard: () => request<Schema["DashboardSummary"]>("/api/dashboard/summary"),
  tasks: (search = "", status: TaskStatus | "" = "") => {
    const params = new URLSearchParams();
    if (search.trim()) params.set("search", search.trim());
    if (status) params.set("status", status);
    const query = params.toString();
    return request<Schema["TaskSummary"][]>(query ? `/api/tasks?${query}` : "/api/tasks");
  },
  createTask: (body: Schema["TaskCreateRequest"]) =>
    request<Schema["TaskDetail"]>("/api/tasks", post(body)),
  task: (id: string) => request<Schema["TaskDetail"]>(taskUrl(id)),
  deleteTask: async (id: string) => {
    await fetchOk(taskUrl(id), { method: "DELETE" });
  },
  messages: (id: string) => request<Schema["TaskMessage"][]>(`${taskUrl(id)}/messages`),
  addMessage: (id: string, body: Schema["MessageCreateRequest"]) =>
    request<Schema["TaskMessage"]>(`${taskUrl(id)}/messages`, post(body)),
  uploadAttachment: (id: string, file: File, text?: string) => {
    const body = new FormData();
    body.append("file", file);
    if (text?.trim()) body.append("text", text.trim());
    return request<Schema["TaskMessage"]>(`${taskUrl(id)}/attachments`, { method: "POST", body });
  },
  importUrl: (id: string, url: string) =>
    request<Schema["TaskMessage"]>(`${taskUrl(id)}/imports`, post({ url })),
  goal: (id: string) => request<Schema["GoalCardVersion"]>(`${taskUrl(id)}/goal`),
  updateGoal: (id: string, body: Schema["GoalUpdateRequest"]) =>
    request<Schema["GoalCardVersion"]>(`${taskUrl(id)}/goal`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  confirmGoal: (id: string, body: Schema["ConfirmationRequest"]) =>
    request<Schema["ConfirmationResponse"]>(`${taskUrl(id)}/goal/confirm`, post(body)),
  plan: (id: string) => request<Schema["PlanDraft"]>(`${taskUrl(id)}/plan`),
  confirmPlan: (id: string, body: Schema["PlanConfirmationRequest"]) =>
    request<Schema["ConfirmationResponse"]>(`${taskUrl(id)}/plan/confirm`, post(body)),
  progress: (id: string) => request<Schema["RunProgress"] | null>(`${taskUrl(id)}/progress`),
  report: (id: string, runId: string) =>
    request<Schema["ReportResponse"]>(`${runUrl(id, runId)}/report`),
  downloadArtifact: (id: string, artifactId: string) =>
    download(`${taskUrl(id)}/artifacts/${encodeURIComponent(artifactId)}`, artifactId),
  artifactText: async (id: string, artifact: Schema["ArtifactRef"], signal?: AbortSignal) => {
    const limit = 2 * 1024 * 1024;
    if (artifact.size_bytes > limit) throw new Error("工件超过 2 MiB 预览上限，请下载查看。");
    const response = await fetchOk(`${taskUrl(id)}/artifacts/${encodeURIComponent(artifact.artifact_id)}`, { signal });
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
    } finally { reader.releaseLock(); }
    if (size !== artifact.size_bytes) throw new Error("工件内容与引用大小不符。");
    const bytes = new Uint8Array(size);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))).map((value) => value.toString(16).padStart(2, "0")).join("");
    if (digest !== artifact.sha256) throw new Error("工件内容与 SHA-256 引用不符。");
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  },
  downloadPackage: (id: string, runId: string) =>
    download(`${runUrl(id, runId)}/reproduction-package`, "reproduction.zip"),
  events: (id: string, cursor?: string, limit = 3) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set("cursor", cursor);
    return request<Schema["EventPage"]>(`${taskUrl(id)}/events?${params}`);
  },
  eventStreamUrl: (id: string, afterSeq: number) =>
    `${taskUrl(id)}/events/stream?after_seq=${afterSeq}`,
  advanceDemo: (id: string, action: DemoAction, revision: number) =>
    request<Schema["TaskDetail"]>(
      `/api/mock/tasks/${encodeURIComponent(id)}/advance`,
      post({ action, expected_revision: revision }),
    ),
};
