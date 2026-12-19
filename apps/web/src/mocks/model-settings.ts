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
const scopes = new Map<string, string>();
const initialDefaults: Defaults = {
  resources: { cpu_millicores: 2000, memory_bytes: 4 * 2 ** 30, disk_bytes: 20 * 2 ** 30 },
  revision: 1,
  budget: {
    max_search_rounds: 100, max_iterations: 300, max_execution_ms: 21_600_000,
    sandbox_ttl_ms: 21_600_000, max_record_bytes: 2 ** 31, max_tokens: 100_000_000, max_cost_usd_micros: null,
  },
};

let defaults = { ...initialDefaults };

export function resetModels() {
  defaults = { ...initialDefaults };
  models.research = initial("research");
  models.execution = initial("execution");
  scopes.clear();
}

export const defaultResources = () => ({ ...defaults.resources });

export function defaultBudget() {
  return { ...defaults.budget };
}

function destination(fields: ModelFields) {
  return fields.endpoint + "（" + fields.model + "）";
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

const modelPath = "*/api/settings/models/:role";
const conflict = () => HttpResponse.json({ detail: { message: "设置已更新，请重新读取后再提交。" } }, { status: 409 });
const invalid = () => HttpResponse.json({ detail: { message: "配置无效，请核对参数。" } }, { status: 422 });
const isRole = (role: unknown): role is Role => role === "research" || role === "execution";

function diagnose({ model }: ModelFields): Diagnostic {
  if (model === "demo-auth") return "auth_failed";
  if (model === "demo-timeout") return "unreachable";
  if (model === "demo-missing") return "model_not_found";
  return "connected";
}

async function updateModel(role: unknown, request: Request, test: boolean) {
  if (!isRole(role)) return invalid();
  const current = models[role];
  const input = await request.json() as ModelUpdate;
  if ("api_key" in input) return invalid();
  if (input.expected_revision !== current.revision) return conflict();
  const { provider, endpoint, model, credential } = input;
  if (provider !== "openai-compatible") return invalid();
  if (!model || !endpoint || normalizeEndpoint(endpoint) !== endpoint) return invalid();
  if (!["keep", "clear", "replace"].includes(credential)) return invalid();
  if (credential === "keep" && (current.provider !== provider || current.endpoint !== endpoint)) return invalid();

  if (test) return HttpResponse.json({ result: diagnose(input) });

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
  http.get("*/api/resources/capabilities", () => HttpResponse.json({
    layer_quota: false, available_bytes: 8 * 2 ** 30, cpu_millicores: 8000, memory_bytes: 16 * 2 ** 30, disk_free_bytes: 120 * 2 ** 30, disk_total_bytes: 256 * 2 ** 30,
  })),
  http.get("*/api/settings/defaults", () => HttpResponse.json(defaults)),
  http.put("*/api/settings/defaults", async ({ request }) => {
    const input = await request.json() as { expected_revision: number; budget: Defaults["budget"]; resources?: Defaults["resources"] };
    if (input.expected_revision !== defaults.revision) return conflict();
    const b = input.budget;
    if (!b || ![b.max_search_rounds, b.max_iterations, b.max_tokens, b.max_cost_usd_micros ?? 0,
        b.max_execution_ms, b.sandbox_ttl_ms].every((n) => Number.isSafeInteger(n) && n >= 0) ||
        !b.max_execution_ms || !b.sandbox_ttl_ms) return invalid();
    defaults.budget = b;
    if (input.resources) defaults.resources = input.resources;
    defaults.revision++;
    return HttpResponse.json(defaults);
  }),
];
