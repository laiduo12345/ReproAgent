import { fetchOk, isMock } from "./client";
import type { Schema } from "./contracts";

export type Sandbox = Schema["SandboxDetail"];
export type SandboxAction = NonNullable<Sandbox["requested_action"]>;
export type Retention = Sandbox["retention_policy"];

export async function mockResource<T>(path: string, init?: RequestInit): Promise<T> {
  if (!isMock) throw new Error("当前服务尚未提供此设置接口。");
  return (await fetchOk("/api/mock/" + path, init)).json();
}

export const sandboxLabels = {
  CREATING: "创建中", READY: "就绪", ACTIVE: "活动中",
  STOPPED: "已停止", EXPIRED: "已过期", DESTROYED: "已销毁",
};

export const sandboxes = {
  list: async (signal: AbortSignal): Promise<Sandbox[]> =>
    (await fetchOk("/api/sandboxes", { signal })).json(),
  control: async (id: string, action: SandboxAction, policy: Retention): Promise<Sandbox> =>
    (await fetchOk("/api/sandboxes/" + encodeURIComponent(id) + "/" + action, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(action === "stop" ? { retention_policy: policy } : {}),
    })).json(),
};
