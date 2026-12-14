import { fetchOk, withConsent, type AskConsent } from "./client";
import type { Schema } from "./contracts";

export type Role = "research" | "execution";
export type ModelSettings = Schema["ModelSettings"];
export type ModelFields = Pick<ModelSettings, "provider" | "endpoint" | "model">;
export type ModelUpdate = Schema["ModelUpdate"];
export type ProbeResult = Schema["ModelDiagnostic"]["result"];
// Diagnostics simulated by the offline examples.
export type Diagnostic = "connected" | "auth_failed" | "login_expired" | "unreachable" | "model_not_found";
export type Defaults = Schema["BudgetDefaults"];

export function normalizeEndpoint(value: string) {
  try {
    const url = new URL(value.trim());
    if (url.protocol !== "https:" && !(url.protocol === "http:" &&
        ["127.0.0.1", "[::1]", "localhost"].includes(url.hostname))) return null;
    if (url.username || url.password || /[?#]/.test(url.href)) return null;
    return url.href.replace(/\/+$/, "");
  } catch {
    return null;
  }
}

function json(body: unknown, scope?: string): RequestInit {
  return {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...(scope && { "X-ReproAgent-Consent": scope }) },
    body: JSON.stringify(body),
  };
}

async function modelRequest<T>(path: string, init: RequestInit): Promise<T> {
  return (await fetchOk("/api/settings/models/" + path, { ...init, redirect: "error" })).json();
}

export const settings = {
  model: (role: Role, signal?: AbortSignal) =>
    modelRequest<ModelSettings>(role, { signal }),
  saveModel: (role: Role, body: ModelUpdate) =>
    modelRequest<ModelSettings>(role, json(body)),
  test: (role: Role, body: ModelUpdate, ask: AskConsent, signal: AbortSignal) =>
    withConsent((scope) => modelRequest<Schema["ModelDiagnostic"]>(role + "/test", {
      ...json(body, scope), method: "POST", signal,
    }), ask, "已取消连接测试，未发送探测请求。"),
  defaults: async (signal?: AbortSignal): Promise<Defaults> =>
    (await fetchOk("/api/settings/defaults", { signal })).json(),
  saveDefaults: async (expected_revision: number, budget: Schema["BudgetLimits"]): Promise<Defaults> =>
    (await fetchOk("/api/settings/defaults", json({ expected_revision, budget } satisfies Schema["BudgetDefaultsUpdate"]))).json(),
};
