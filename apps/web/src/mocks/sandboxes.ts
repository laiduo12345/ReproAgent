import { http, HttpResponse } from "msw";
import type { Sandbox } from "../api/resources";

const rows = new Map<string, Sandbox>();
const MiB = 1024 * 1024;

export function registerSandbox(
  task: { id: string; title: string }, status: Sandbox["status"] = "ACTIVE", ttlMs = 900_000,
) {
  const now = Date.now();
  const active = status === "ACTIVE";
  const id = "sb-" + task.id;
  rows.set(id, {
    sandbox_id: id, task_id: task.id, task_title: task.title, run_id: task.id + "-run-1",
    status, quota: { cpu_millicores: 1000, memory_bytes: 512 * MiB, pids: 128 },
    usage: active ? { cpu_millicores: 320, memory_bytes: 146 * MiB, pids: 6 } : null,
    started_at: new Date(now - 187_000).toISOString(), stopped_at: active ? null : new Date(now - 90_000).toISOString(),
    ttl_expires_at: new Date(now + (status === "EXPIRED" ? -1000 : active ? ttlMs : 300_000)).toISOString(),
    sampled_at: active ? new Date(now).toISOString() : null, cleanup_reason: null, cleanup_outcome: null,
    retention_policy: active ? "destroy_on_stop" : "retain_until_ttl",
    requested_action: null, action_requested_at: null, cleanup: null,
  });
}

export function finishSandbox(taskId: string) {
  const row = rows.get("sb-" + taskId);
  if (row?.status === "ACTIVE" && !row.requested_action) {
    row.status = "DESTROYED";
    row.stopped_at = new Date().toISOString();
    row.usage = null;
  }
}

// Model the two independent handoffs (API acknowledgement, then supervisor result).
export function snapshot(now = Date.now()) {
  for (const row of rows.values()) {
    if (row.status === "DESTROYED") continue;
    const expired = now >= Date.parse(row.ttl_expires_at);
    if (expired) row.status = "EXPIRED";
    const due = row.action_requested_at !== null && now - Date.parse(row.action_requested_at) >= 1200;
    if (expired ? now - Date.parse(row.ttl_expires_at) < 30_000 : !due) continue;

    const keep = !expired && row.requested_action === "stop" && row.retention_policy === "retain_until_ttl";
    row.cleanup = expired ? "ttl_expired" : row.requested_action === "release" ? "released" : keep ? "stopped" : "destroyed";
    row.status = keep ? "STOPPED" : "DESTROYED";
    row.cleanup_reason = expired ? "ttl_expired" : row.requested_action;
    row.cleanup_outcome = keep ? "retained" : "destroyed";
    row.stopped_at ??= new Date(now).toISOString();
    row.usage = null;
    row.requested_action = null;
    row.action_requested_at = null;
  }
  return [...rows.values()];
}

export const sandboxHandlers = [
  http.get("*/api/sandboxes", () => HttpResponse.json(snapshot())),
  http.post("*/api/sandboxes/:id/:action", async ({ params, request }) => {
    const body = await request.json() as { retention_policy?: string };
    const action = params.action;
    const row = snapshot().find((item) => item.sandbox_id === params.id);
    if (!row || (action !== "stop" && action !== "release")) return new HttpResponse(null, { status: 404 });
    if (row.requested_action || !["READY", "ACTIVE", "STOPPED"].includes(row.status) ||
        (action === "stop" && row.status === "STOPPED")) {
      return HttpResponse.json({ detail: { code: "sandbox_conflict", message: "沙箱状态已变化，请刷新后核对。" } }, { status: 409 });
    }
    if (Object.keys(body).some((key) => action !== "stop" || key !== "retention_policy")) {
      return new HttpResponse(null, { status: 422 });
    }
    if (action === "stop") {
      const policy = body.retention_policy === undefined ? "destroy_on_stop" : body.retention_policy;
      if (policy !== "destroy_on_stop" && policy !== "retain_until_ttl") {
        return new HttpResponse(null, { status: 422 });
      }
      row.retention_policy = policy;
    }
    row.requested_action = action;
    row.action_requested_at = new Date().toISOString();
    return HttpResponse.json(row, { status: 202 });
  }),
];
