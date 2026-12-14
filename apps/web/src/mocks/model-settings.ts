import { http, HttpResponse } from "msw";
import {
  normalizeEndpoint, type Defaults, type Diagnostic, type ModelFields,
  type ModelSettings, type ModelUpdate, type Role,
} from "../api/model-settings";

function initial(role: Role): ModelSettings {
  return {
    revision: 1, provider: "openai-compatible", model: role + "-mini",
    endpoint: "https://" + role + ".example.test/v1", masked_key: "••••••••",
  };
}
const models = { research: initial("research"), execution: initial("execution") };
const tests = new Map<Role, { scope: string; draft: string }>();
const scopes = new Map<string, string>();
const defaults: Defaults = {
  revision: 1,
  budget: {
    max_search_rounds: 3, max_iterations: 2, max_execution_ms: 120_000,
    sandbox_ttl_ms: 300_000, max_tokens: 20_000, max_cost_usd_micros: null,
  },
};

export function resetModels() {
  models.research = initial("research");
  models.execution = initial("execution");
  tests.clear();
  scopes.clear();
}

export function defaultBudget() {
  return { ...defaults.budget };
}

function destination(fields: ModelFields) {
  const location = fields.provider === "codex" ? "Codex CLI 当前登录的服务" : fields.endpoint;
  return location + "（" + (fields.model || "默认模型") + "）";
}

export function taskDestinations() {
  const research = destination(models.research);
  const execution = destination(models.execution);
  const key = JSON.stringify([models.research, models.execution].map(
    ({ provider, endpoint, model }) => [provider, endpoint, model],
  ));
  if (!scopes.has(key)) scopes.set(key, "demo-task-" + crypto.randomUUID());
  return { research, execution, scope: scopes.get(key)! };
}

const root = "*/api/mock/settings";
const modelPath = "*/api/settings/models/:role";
const conflict = () => HttpResponse.json({ detail: { message: "设置已更新，请重新读取后再提交。" } }, { status: 409 });
const invalid = () => HttpResponse.json({ detail: { message: "配置无效，请核对参数。" } }, { status: 422 });
const isRole = (role: unknown): role is Role => role === "research" || role === "execution";

function diagnose({ model, provider }: ModelFields): Diagnostic {
  if (model === "demo-auth") return "auth_failed";
  if (model === "demo-timeout") return "unreachable";
  if (model === "demo-missing") return "model_not_found";
  if (model === "demo-expired" && provider === "codex") return "login_expired";
  return "connected";
}

async function updateModel(role: unknown, request: Request, test: boolean) {
  if (!isRole(role)) return invalid();
  const current = models[role];
  const input = await request.json() as ModelUpdate;
  if ("api_key" in input) return invalid();
  if (input.expected_revision !== current.revision) return conflict();
  const { provider, endpoint, model, credential } = input;
  if (provider !== "codex" && provider !== "openai-compatible") return invalid();
  if (provider === "openai-compatible" && (!model || !endpoint || normalizeEndpoint(endpoint) !== endpoint)) return invalid();
  if (provider === "codex" && (endpoint || credential !== "clear")) return invalid();
  if (!["keep", "clear", "replace"].includes(credential)) return invalid();
  if (credential === "keep" && (current.provider !== provider || current.endpoint !== endpoint)) return invalid();

  if (test) {
    const draft = JSON.stringify([current.revision, provider, endpoint, model, credential]);
    const scope = request.headers.get("X-ReproAgent-Consent");
    if (!scope) {
      const token = "demo-test-" + crypto.randomUUID();
      tests.set(role, { scope: token, draft });
      return HttpResponse.json({ detail: {
        code: "outbound_consent_required", scope: token,
        message: role + " 将向 " + destination(input) +
          " 发送模型名和固定短消息“ping”，仅用于测试连接。不会附带对话、文件或实验数据。",
      } }, { status: 403 });
    }
    const challenge = tests.get(role);
    if (challenge?.scope !== scope || challenge.draft !== draft) {
      return HttpResponse.json({ detail: { code: "outbound_denied", message: "测试授权已失效，请重新测试。" } }, { status: 403 });
    }
    tests.delete(role);
    return HttpResponse.json({ result: diagnose(input) });
  }

  tests.delete(role);
  models[role] = {
    revision: current.revision + 1, provider, endpoint, model,
    masked_key: credential === "keep" ? current.masked_key : credential === "replace" ? "••••••••" : null,
  };
  return HttpResponse.json(models[role]);
}

export const settingsHandlers = [
  http.get(modelPath, ({ params }) => isRole(params.role) ? HttpResponse.json(models[params.role]) : invalid()),
  http.put(modelPath, ({ params, request }) => updateModel(params.role, request, false)),
  http.post(modelPath + "/test", ({ params, request }) => updateModel(params.role, request, true)),
  http.get(root + "/defaults", () => HttpResponse.json(defaults)),
  http.put(root + "/defaults", async ({ request }) => {
    const input = await request.json() as { expected_revision: number; budget: Defaults["budget"] };
    if (input.expected_revision !== defaults.revision) return conflict();
    const b = input.budget;
    if (!b || ![b.max_search_rounds, b.max_iterations, b.max_tokens, b.max_cost_usd_micros ?? 0,
        b.max_execution_ms, b.sandbox_ttl_ms].every((n) => Number.isSafeInteger(n) && n >= 0) ||
        !b.max_execution_ms || !b.sandbox_ttl_ms) return invalid();
    defaults.budget = b;
    defaults.revision++;
    return HttpResponse.json(defaults);
  }),
];
