import type { Schema, TaskStatus } from "./contracts";
import type { DemoAction } from "./demo";

export const isMock = import.meta.env.VITE_API_MODE === "mock";

export class ApiRequestError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly detail?: Schema["ApiErrorDetail"],
  ) {
    super(message);
  }
}

export async function fetchOk(path: string, init?: RequestInit) {
  const response = await fetch(path, init);
  if (!response.ok) {
    const error: Schema["ApiError"] | Schema["HTTPValidationError"] | undefined =
      await response.json().catch(() => undefined);
    const detail = Array.isArray(error?.detail) ? undefined : error?.detail;
    throw new ApiRequestError(
      detail?.message || `请求失败（HTTP ${response.status}）`, response.status, detail,
    );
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
export const artifactUrl = (id: string, artifactId: string) =>
  `${taskUrl(id)}/artifacts/${encodeURIComponent(artifactId)}`;
const runUrl = (id: string, runId: string) =>
  `${taskUrl(id)}/runs/${encodeURIComponent(runId)}`;

export type AskConsent = (message: string) => Promise<boolean>;

// Only opt in for operations that guarantee a challenge has no side effects.
async function withTaskConsent<T>(
  send: (scope?: string) => Promise<T>,
  ask: AskConsent,
  cancelled: string,
): Promise<T> {
  try {
    return await send();
  } catch (error) {
    if (!(error instanceof ApiRequestError) || error.status !== 403 ||
        error.detail?.code !== "outbound_consent_required") throw error;
    const { message, scope } = error.detail;
    if (typeof message !== "string" || !message.trim() ||
        typeof scope !== "string" || !/^[!-~]+$/.test(scope)) throw error;
    if (!(await ask(message))) throw new Error(cancelled);
    // A changed scope on retry must be reviewed on a new submission.
    return send(scope);
  }
}

function createTask(body: Schema["TaskCreateRequest"], ask: AskConsent) {
  const init = post(body);
  return withTaskConsent((scope) => {
    const headers = new Headers(init.headers);
    if (scope) headers.set("X-ReproAgent-Consent", scope);
    return request<Schema["TaskDetail"]>("/api/tasks", { ...init, headers });
  }, ask, "已取消外发授权，未创建任务。");
}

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
  createTask,
  approvals: (id: string, signal?: AbortSignal) =>
    request<Schema["Approval"][]>(`${taskUrl(id)}/approvals`, { signal }),
  decide: (id: string, requestId: string, body: Schema["DecisionInput"]) =>
    request<Schema["Approval"]>(`${taskUrl(id)}/approvals/${encodeURIComponent(requestId)}/decision`, post(body)),
  consent: (id: string, signal: AbortSignal) =>
    request<Schema["OfflineConsent"] | Schema["OutboundGrant"]>(`${taskUrl(id)}/consent`, { signal }),
  task: (id: string) => request<Schema["TaskDetail"]>(taskUrl(id)),
  control: (id: string, action: Schema["Controls"]["allowed_actions"][number],
    body: Schema["TaskCommand"] | Schema["CancelCommand"]) =>
    request<Schema["ControlResult"]>(`${taskUrl(id)}/${action}`, post(body)),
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
  researchVersions: (id: string) => request<Schema["ResearchVersions"]>(`${taskUrl(id)}/research/versions`),
  researchFeedback: (id: string, body: Schema["ResearchFeedback"]) =>
    request<Schema["ResearchReceipt"]>(`${taskUrl(id)}/research/feedback`, post(body)),
  researchOutcome: (id: string) =>
    request<Schema["ResearchOutcome"] | null>(`${taskUrl(id)}/research-outcome`),
  confirmPlan: (id: string, body: Schema["PlanConfirmationRequest"]) =>
    request<Schema["ConfirmationResponse"]>(`${taskUrl(id)}/plan/confirm`, post(body)),
  progress: (id: string) => request<Schema["RunProgress"] | null>(`${taskUrl(id)}/progress`),
  budget: (id: string, runId?: string, signal?: AbortSignal) =>
    request<Schema["TaskBudget"]>(`${taskUrl(id)}/budget` + (runId ? "?run_id=" + encodeURIComponent(runId) : ""), { signal }),
  rerun: (id: string, run: string, body: Schema["RunReplay"]) =>
    request<Schema["RunReceipt"]>(`${runUrl(id, run)}/rerun`, post(body)),
  clone: (id: string, body: Schema["CloneCommand"], ask: AskConsent) => withTaskConsent(scope => {
    const init = post(body);
    const headers = new Headers(init.headers);
    if (scope) headers.set("X-ReproAgent-Consent", scope);
    return request<Schema["CloneReceipt"]>(`${taskUrl(id)}/clone`, { ...init, headers });
  }, ask, "已取消外发授权，未克隆任务。"),
  runs: (id: string, signal?: AbortSignal) =>
    request<Schema["RunSummary"][]>(`${taskUrl(id)}/runs`, { signal }),
  run: (id: string, runId: string, signal?: AbortSignal) =>
    request<Schema["RunDetail"]>(runUrl(id, runId), { signal }),
  report: (id: string, runId: string) =>
    request<Schema["ReportResponse"]>(`${runUrl(id, runId)}/report`),
  downloadArtifact: (id: string, artifactId: string) =>
    download(artifactUrl(id, artifactId), artifactId),
  downloadPackage: (id: string, runId: string) =>
    download(`${runUrl(id, runId)}/reproduction-package`, "reproduction.zip"),
  events: (id: string, cursor?: string, limit = 50, signal?: AbortSignal) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set("cursor", cursor);
    return request<Schema["EventPage"]>(`${taskUrl(id)}/events?${params}`, { signal });
  },
  eventStreamUrl: (id: string, afterSeq: number) =>
    `${taskUrl(id)}/events/stream?after_seq=${afterSeq}`,
  advanceDemo: (id: string, action: DemoAction, revision: number) =>
    request<Schema["TaskDetail"]>(
      `/api/mock/tasks/${encodeURIComponent(id)}/advance`,
      post({ action, expected_revision: revision }),
    ),
};
