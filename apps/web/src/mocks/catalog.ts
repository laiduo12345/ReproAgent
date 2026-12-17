import { http, HttpResponse } from "msw";
import type { Schema } from "../api/contracts";
import type { CatalogView, Provider, Selection } from "../api/catalog";

const mockModel = (id: string): Schema["Model"] => ({ id, upstream: id, alias: "", enabled: true, host_rate: false });
let providers: Provider[] = [
  { id: "local", name: "本地网关", enabled: true, kind: "openai-compatible", endpoint: "http://127.0.0.1:9000/v1",
    keys: [], models: [mockModel("demo-research"), mockModel("demo-coder")] },
  { id: "cli", name: "Codex CLI", enabled: true, kind: "codex", endpoint: "", keys: [], models: [mockModel("demo-execution")] },
];
let revision = 1;
let defaults = { research: "demo-research", execution: "demo-execution" };
const tasks = new Map<string, Selection>();
const conflict = () => HttpResponse.json({ detail: { code: "model_revision_conflict", message: "模型版本已变更。" } }, { status: 409 });
const catalog = () => HttpResponse.json<CatalogView>({
  catalog: { providers, revision, defaults }, references: {}, offline: false, credential_store: null, credential_issue: null,
});
function options(id?: string): Selection {
  const current = id && tasks.get(id) || {
    offline: false, revision: 1, selected: { ...defaults }, valid: { research: true, execution: true }, history: [],
  };
  return { ...current, models: providers.filter(p => p.enabled).flatMap(p => p.models.filter(m => m.enabled).map(m => {
    const target = (role: string) => ({ scope: id ? [id, current.revision, role, m.id].join("-") : null,
      fingerprint: [p.id, m.id, role, revision].join("-"), destination: p.endpoint || "宿主机登录" });
    return { id: m.id, name: m.alias || m.upstream || "宿主默认", upstream: m.upstream, provider: p.name,
      targets: { research: target("research"), execution: target("execution") } };
  })) };
}
export function matchesSelection(input: Schema["TaskCreateRequest"]) {
  const current = options();
  return (["research", "execution"] as const).every(role => {
    const id = input.model_selection?.[role] ?? current.selected[role];
    const model = current.models.find(m => m.id === id);
    return model && model.targets[role].fingerprint === input.expected_model_fingerprints?.[role];
  });
}

export function initSelection(id: string, picks: Schema["TaskCreateRequest"]["model_selection"]) {
  tasks.set(id, { ...options(id), selected: { ...defaults, ...picks } });
}
export const catalogHandlers = [
  http.get("*/api/settings/model-catalog", catalog),
  http.get("*/api/settings/model-defaults", () => HttpResponse.json(defaults)),
  http.get("*/api/model-options", () => HttpResponse.json(options())),
  http.get("*/api/tasks/:id/model-selection", ({ params }) => HttpResponse.json(options(String(params.id)))),
  http.put("*/api/tasks/:id/model-selection", async ({ params, request }) => {
    const id = String(params.id);
    const current = options(id);
    const body = await request.json() as Schema["Switch"];
    const target = current.models.find(m => m.id === body.model_id)?.targets[body.role];
    if (!target || current.revision !== body.expected_selection_revision ||
        target.scope !== request.headers.get("X-ReproAgent-Consent")) return conflict();
    tasks.set(id, { ...current, revision: current.revision + 1, selected: { ...current.selected, [body.role]: body.model_id } });
    return HttpResponse.json(options(id));
  }),
  http.put("*/api/settings/model-defaults", async ({ request }) => {
    const body = await request.json() as Schema["DefaultUpdate"];
    if (body.expected_revision !== revision) return conflict();
    defaults = { research: body.research, execution: body.execution };
    revision++;
    return catalog();
  }),
  http.put("*/api/settings/providers/:id", async ({ request }) => {
    const body = await request.json() as Schema["ProviderUpdate"];
    if (body.expected_revision !== revision || Object.keys(body.replacements ?? {}).length) return conflict();
    providers = [...providers.filter(p => p.id !== body.provider.id), { keys: [], models: [], ...body.provider }];
    revision++;
    return catalog();
  }),
  http.delete("*/api/settings/providers/:id", ({ params }) => {
    providers = providers.filter(p => p.id !== params.id);
    revision++;
    return catalog();
  }),
  http.post("*/api/settings/providers/:id/:op", ({ params }) => {
    return HttpResponse.json({ result: "connected", models: params.op === "discover" ? ["demo-chat", "demo-fast"] : [] });
  }),
];
