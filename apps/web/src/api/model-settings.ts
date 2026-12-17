import { fetchOk, withConsent, type AskConsent } from "./client";
import type { Schema } from "./contracts";

export type Role = "research" | "execution";
export type ModelSettings = Schema["ModelSettings"];
export type ModelFields = Pick<ModelSettings, "provider" | "endpoint" | "model">;
export type ModelUpdate = Schema["ModelUpdate"];
export type ProbeResult = Schema["ModelDiagnostic"]["result"];
export const probeFailures: Record<Exclude<ProbeResult, "connected">, string> = {
  auth_failed: "服务拒绝了鉴权（401），请检查 API Key。",
  access_denied: "服务拒绝访问（403），请检查账户和模型权限。",
  cli_unavailable: "无法启动 Codex CLI，请检查安装路径和执行权限。",
  login_expired: "Codex 登录已失效，请在运行 API 的环境中执行 codex login。",
  unreachable: "无法连接模型服务，请核对地址、端口和网络。",
  timeout: "请求超时，请检查网络或稍后重试。",
  tls_failed: "证书验证失败，请检查域名和证书链。",
  rate_limited: "服务限流或额度不足（429），请检查配额并稍后重试。",
  endpoint_not_found: "未找到接口（404），请检查 Base URL 和 API 路径。",
  model_not_found: "服务未找到所选模型，请核对上游模型 ID。",
  invalid_response: "返回格式不符合 OpenAI 兼容协议，请核对服务类型和路径。",
  provider_error: "模型服务未返回有效结果，请检查服务状态。",
};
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
