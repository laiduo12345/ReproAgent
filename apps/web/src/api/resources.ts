import { fetchOk, isMock } from "./client";

// UI-06 MSW only. Replace projections with generated #46 types at integration.
export type SandboxAction = "stop" | "release";
export type Retention = "destroy_on_stop" | "retain_until_ttl";
export type Sandbox = {
  sandbox_id: string;
  task_id: string;
  task_title: string;
  run_id: string | null;
  status: "CREATING" | "READY" | "ACTIVE" | "STOPPED" | "EXPIRED" | "DESTROYED";
  quota: { cpu_millicores: number; memory_bytes: number; pids: number };
  usage: { cpu_millicores: number; memory_bytes: number; pids: number } | null;
  started_at: number | null;
  stopped_at: number | null;
  ttl_expires_at: number;
  retention_policy: Retention;
  requested_action: SandboxAction | null;
  action_requested_at: number | null;
  cleanup: "retry" | "ttl_expired" | "released" | "stopped" | null;
};

export async function mockResource<T>(path: string, init?: RequestInit): Promise<T> {
  if (!isMock) throw new Error("当前服务尚未提供此设置接口。");
  return (await fetchOk("/api/mock/" + path, init)).json();
}

export const sandboxes = {
  list: (signal: AbortSignal) => mockResource<Sandbox[]>("sandboxes", { signal }),
  control: (id: string, action: SandboxAction, policy: Retention) =>
    mockResource<Sandbox>("sandboxes/" + encodeURIComponent(id) + "/" + action, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(action === "stop" ? { retention_policy: policy } : {}),
    }),
};
