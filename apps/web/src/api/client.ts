import { clearDraft, draftKey } from "../draftStorage";
import { authorized, expired, isShell } from "./session";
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
  const response = await fetch(path, authorized(init));
  if (response.status === 401) expired();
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

export interface Submission {
  id: string;
  signal: AbortSignal;
  previous?: string;
}

async function submit<T>(path: string, init: RequestInit, input?: Submission): Promise<T> {
  const headers = new Headers(init.headers);
  if (input) headers.set("X-Submission-ID", input.id);
  if (input?.previous !== undefined) headers.set("X-Previous-Input", input.previous);
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 60_000);
  const cancel = () => controller.abort();
  input?.signal.addEventListener("abort", cancel);
  if (input?.signal.aborted) cancel();
  try {
    return await request<T>(path, { ...init, headers, signal: controller.signal });
  } catch (error) {
    if (controller.signal.aborted) throw new Error(input?.signal.aborted ? "已取消提交" : "提交超时，正在核对已保存的消息");
    throw error;
  } finally {
    window.clearTimeout(timer);
    input?.signal.removeEventListener("abort", cancel);
  }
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

async function download(path: string, fallbackName: string) {
  if (isShell()) {
    const anchor = document.createElement("a");
    anchor.href = path;
    anchor.download = fallbackName;
    anchor.click();
    return;
  }
  const response = await fetchOk(path);
  const filename = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/i)?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename ?? fallbackName;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Only a rejected admission can be continued. A timeout after dispatch is not safe to replay.
async function submitLink<T>(id: string, path: string, init: RequestInit, input?: Submission): Promise<T> {
  try {
    return await submit<T>(path, init, input);
  } catch (error) {
    if (!(error instanceof ApiRequestError) || error.detail?.code !== "request_limit_exceeded") throw error;
    const items = await api.approvals(id, input?.signal);
    const pending = items.find(item => item.status === "pending" && item.request_budget?.restart === false);
    if (!pending) throw error;
    const show = new CustomEvent("reproagent:budget", { detail: id, cancelable: true });
    if (window.dispatchEvent(show)) throw error;
    while (!input?.signal.aborted) {
      await new Promise(resolve => window.setTimeout(resolve, 500));
      const approvals = await api.approvals(id, input?.signal);
      const item = approvals.find(item => item.request_id === pending.request_id);
      if (item?.status === "pending") continue;
      if (item?.status !== "resolved" || item.decision !== "extend") throw error;
      return submit<T>(path, init, input);
    }
    throw error;
  }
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
  createTask: (body: Schema["TaskCreateRequest"], input?: Submission) =>
    submit<Schema["TaskDetail"]>("/api/tasks", post(body), input),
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
    await Promise.all([clearDraft(draftKey(id)), clearDraft(draftKey(id, "research"))]).catch(() => {});
  },
  messages: (id: string) => request<Schema["TaskMessage"][]>(`${taskUrl(id)}/messages`),
  addMessage: (id: string, body: Schema["MessageCreateRequest"], input?: Submission) =>
    submit<Schema["TaskMessage"]>(`${taskUrl(id)}/messages`, post(body), input),
  retryClarification: (id: string, replyId: string) =>
    submit<Schema["TaskDetail"]>(`${taskUrl(id)}/messages/${encodeURIComponent(replyId)}/retry`, post({})),
  stopClarification: (id: string, turn: string) =>
    submit<{ status: string }>(`${taskUrl(id)}/clarifications/${encodeURIComponent(turn)}/stop`, post({})),
  stageFile: (id: string, file: File, input: Submission) => {
    const body = new FormData();
    body.append("file", file);
    return submit<{ upload_id: string }>(`${taskUrl(id)}/uploads`, { method: "POST", body }, input);
  },
  uploadAttachment: (id: string, file: File, text?: string, input?: Submission) => {
    const body = new FormData();
    body.append("file", file);
    if (text?.trim()) body.append("text", text.trim());
    return submit<Schema["TaskMessage"]>(`${taskUrl(id)}/attachments`, { method: "POST", body }, input);
  },
  importUrl: (id: string, url: string, input?: Submission) =>
    submitLink<Schema["TaskMessage"]>(id, `${taskUrl(id)}/imports`, post({ url }), input),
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
  cancelInput: (id: string, key: string) =>
    submit<Schema["InputRequest"]>(`${taskUrl(id)}/research/inputs/${key}/cancel`, post({})),
  researchVersions: (id: string) => request<Schema["ResearchVersions"]>(`${taskUrl(id)}/research/versions`),
  retryResearch: (id:string, job:string, body: Schema["RetryResearch"]) =>
    submit<Schema["ResearchReceipt"]>(`${taskUrl(id)}/research/jobs/${encodeURIComponent(job)}/retry`,post(body)),
  revalidate: (id:string, body:Schema["RevalidateResearch"]) =>
    submit<Schema["ResearchReceipt"]>(`${taskUrl(id)}/research/versions/${body.draft_version.version}/revalidate`,post(body)),
  researchMessage: (id: string, body: Schema["ResearchMessage"], input: Submission) =>
    body.url ? submitLink<Schema["ResearchReceipt"]>(id, `${taskUrl(id)}/research/messages`, post(body), input) :
    submit<Schema["ResearchReceipt"]>(`${taskUrl(id)}/research/messages`, post(body), input),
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
  clone: (id: string, body: Schema["CloneCommand"]) =>
    request<Schema["CloneReceipt"]>(`${taskUrl(id)}/clone`, post(body)),
  runs: (id: string, signal?: AbortSignal) =>
    request<Schema["RunSummary"][]>(`${taskUrl(id)}/runs`, { signal }),
  run: (id: string, runId: string, signal?: AbortSignal) =>
    request<Schema["RunDetail"]>(runUrl(id, runId), { signal }),
  report: (id: string, runId: string) =>
    request<Schema["ReportResponse"]>(`${runUrl(id, runId)}/report`),
  downloadArtifact: (id: string, artifactId: string) =>
    download(artifactUrl(id, artifactId), artifactId),
  downloadPackage: async (id: string, runId: string) => {
    const path = runUrl(id, runId);
    const url = `${path}/reproduction-package`;
    if (isMock) return download(url, "reproduction.zip");
    // Keep retryable metadata errors in the panel. Let the browser stream large ZIPs to disk.
    const run = await request<Schema["RunDetail"]>(path, { cache: "no-store" });
    if (!run.reproduction_package?.available) throw new Error("复现包不可用，请刷新运行记录。");
    const link = document.createElement("a");
    link.href = url;
    link.download = "reproduction.zip";
    link.click();
  },
  events: (id: string, cursor?: string, limit = 50, signal?: AbortSignal) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set("cursor", cursor);
    return request<Schema["EventPage"]>(`${taskUrl(id)}/events?${params}`, { signal });
  },
  eventStreamUrl: (id: string, afterSeq: number) =>
    `${taskUrl(id)}/events/stream?after_seq=${afterSeq}&clarifications=true`,
  advanceDemo: (id: string, action: DemoAction, revision: number) =>
    request<Schema["TaskDetail"]>(
      `/api/mock/tasks/${encodeURIComponent(id)}/advance`,
      post({ action, expected_revision: revision }),
    ),
};
