import type { Schema, TaskStatus } from "./contracts";
import type { DemoAction } from "./demo";

export const isMock = import.meta.env.VITE_API_MODE === "mock";

async function fetchOk(path: string, init?: RequestInit) {
  const response = await fetch(path, init);
  if (!response.ok) {
    const error:
      Schema["ApiError"] | Schema["HTTPValidationError"] | undefined =
      await response.json().catch(() => undefined);
    const detail = error?.detail;
    const message =
      detail && typeof detail === "object" && "message" in detail
        ? detail.message
        : undefined;
    throw new Error(response.status === 501 ? '此业务接口尚未由后端实现（HTTP 501），可在 Mock 模式验收前端交互。' : message || `请求失败（HTTP ${response.status}）`);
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
  const filename = response.headers
    .get("Content-Disposition")
    ?.match(/filename="([^"]+)"/i)?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename ?? fallbackName;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const api = {
  previewArtifact: async (id: string, artifactId: string) => {
    const response = await fetchOk(
      `${taskUrl(id)}/artifacts/${encodeURIComponent(artifactId)}`,
    );
    const type = response.headers.get("Content-Type") ?? "";
    if (
      !type.startsWith("text/") &&
      !type.includes("json") &&
      !/\.(txt|log|json|csv|md|py|patch|diff)$/i.test(artifactId)
    )
      throw new Error("此工件不支持文本预览，请下载查看。");
    const reader = response.body?.getReader();
    if (!reader) throw new Error("无法读取工件内容。");
    const chunks: Uint8Array[] = [];
    let size = 0;
    try {
      while (true) {
        const item = await reader.read();
        if (item.done) break;
        size += item.value.byteLength;
        if (size > 1_048_576) {
          await reader.cancel();
          throw new Error("工件超过 1 MiB，请下载查看。");
        }
        chunks.push(item.value);
      }
    } finally {
      reader.releaseLock();
    }
    const content = new Uint8Array(size);
    let offset = 0;
    for (const chunk of chunks) {
      content.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return new TextDecoder("utf-8", { fatal: true }).decode(content);
  },
  health: () => request<Schema["HealthResponse"]>("/api/health"),
  dashboard: () =>
    request<Schema["DashboardSummary"]>("/api/dashboard/summary"),
  tasks: (search = "", status: TaskStatus | "" = "") => {
    const params = new URLSearchParams();
    if (search.trim()) params.set("search", search.trim());
    if (status) params.set("status", status);
    const query = params.toString();
    return request<Schema["TaskSummary"][]>(
      query ? `/api/tasks?${query}` : "/api/tasks",
    );
  },
  createTask: (body: Schema["TaskCreateRequest"]) =>
    request<Schema["TaskDetail"]>("/api/tasks", post(body)),
  task: (id: string) => request<Schema["TaskDetail"]>(taskUrl(id)),
  messages: (id: string) =>
    request<Schema["TaskMessage"][]>(`${taskUrl(id)}/messages`),
  addMessage: (id: string, body: Schema["MessageCreateRequest"]) =>
    request<Schema["TaskMessage"]>(`${taskUrl(id)}/messages`, post(body)),
  goal: (id: string) =>
    request<Schema["GoalCardVersion"]>(`${taskUrl(id)}/goal`),
  confirmGoal: (id: string, body: Schema["ConfirmationRequest"]) =>
    request<Schema["ConfirmationResponse"]>(
      `${taskUrl(id)}/goal/confirm`,
      post(body),
    ),
  plan: (id: string) => request<Schema["PlanDraft"]>(`${taskUrl(id)}/plan`),
  confirmPlan: (id: string, body: Schema["PlanConfirmationRequest"]) =>
    request<Schema["ConfirmationResponse"]>(
      `${taskUrl(id)}/plan/confirm`,
      post(body),
    ),
  progress: (id: string) =>
    request<Schema["RunProgress"] | null>(`${taskUrl(id)}/progress`),
  report: (id: string, runId: string) =>
    request<Schema["ReportResponse"]>(`${runUrl(id, runId)}/report`),
  downloadArtifact: (id: string, artifactId: string) =>
    download(
      `${taskUrl(id)}/artifacts/${encodeURIComponent(artifactId)}`,
      artifactId,
    ),
  downloadPackage: (id: string, runId: string) =>
    download(`${runUrl(id, runId)}/reproduction-package`, "reproduction.zip"),
  events: (id: string, cursor?: string) => {
    const params = new URLSearchParams({ limit: "3" });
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
