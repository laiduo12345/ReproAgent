import { fetchOk } from "./client";
import type { Schema } from "./contracts";

export type Selection = Schema["Selection"];
export type CatalogView = Schema["CatalogView"];
export type Provider = Schema["Provider"] & {
  keys: Schema["Credential"][];
  models: Schema["Model"][];
};

async function request<T>(path: string, method = "GET", body?: unknown, scope?: string): Promise<T> {
  return (await fetchOk("/api/" + path, {
    method, redirect: "error", cache: "no-store",
    headers: { ...(body !== undefined && { "Content-Type": "application/json" }), ...(scope && { "X-ReproAgent-Consent": scope }) },
    body: body ? JSON.stringify(body) : undefined,
  })).json();
}

const selectionPath = (taskId: string) => "tasks/" + encodeURIComponent(taskId) + "/model-selection";
export const models = {
  catalog: () => request<CatalogView>("settings/model-catalog"),
  defaults: (body: Schema["DefaultUpdate"]) => request<CatalogView>("settings/model-defaults", "PUT", body),
  save: (body: Schema["ProviderUpdate"]) =>
    request<CatalogView>("settings/providers/" + body.provider.id, "PUT", body),
  remove: (id: string, revision: number) =>
    request<CatalogView>("settings/providers/" + id + "?expected_revision=" + revision, "DELETE"),
  probe: (id: string, op: "test" | "discover", body: Schema["Probe"]) =>
    request<Schema["ProbeResponse"]>("settings/providers/" + id + "/" + op, "POST", body),
  choices: (taskId?: string) => request<Selection>(taskId ? selectionPath(taskId) : "model-options"),
  switch: (taskId: string, body: Schema["Switch"], scope: string) =>
    request<Selection>(selectionPath(taskId), "PUT", body, scope),
};
