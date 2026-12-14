import { fetchOk, withConsent, type AskConsent } from "./client";
import type { Schema } from "./contracts";
import { mockResource } from "./resources";

export type Role = "research" | "execution";
export type ModelFields = {
  provider: "codex" | "openai-compatible";
  endpoint: string;
  model: string;
};
export type ModelSettings = ModelFields & { revision: number; masked_key: string | null };
export type ModelUpdate = ModelFields & {
  expected_revision: number;
  credential: "keep" | "replace" | "clear";
};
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

export const settings = {
  model: (role: Role, signal?: AbortSignal) =>
    mockResource<ModelSettings>("settings/models/" + role, { signal }),
  saveModel: (role: Role, body: ModelUpdate) =>
    mockResource<ModelSettings>("settings/models/" + role, json(body)),
  test: (role: Role, body: ModelUpdate, ask: AskConsent, signal: AbortSignal) =>
    withConsent((scope) => mockResource<{ result: Diagnostic }>("settings/models/" + role + "/test", {
      ...json(body, scope), method: "POST", signal,
    }), ask, "已取消连接测试，未发送探测请求。"),
  defaults: async (signal?: AbortSignal): Promise<Defaults> =>
    (await fetchOk("/api/settings/defaults", { signal })).json(),
  saveDefaults: async (expected_revision: number, budget: Schema["BudgetLimits"]): Promise<Defaults> =>
    (await fetchOk("/api/settings/defaults", json({ expected_revision, budget } satisfies Schema["BudgetDefaultsUpdate"]))).json(),
};
