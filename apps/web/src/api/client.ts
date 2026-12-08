import type { paths } from "./generated";
import type { DemoTask, DemoTaskDetail, EventPage } from "./demo";
export const isMock = import.meta.env.VITE_API_MODE === "mock";
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) throw new Error(`请求失败（HTTP ${response.status}）`);
  return response.json() as Promise<T>;
}
type Health =
  paths["/api/health"]["get"]["responses"][200]["content"]["application/json"];
export const api = {
  health: () => request<Health>("/api/health"),
  tasks: () => request<DemoTask[]>("/api/tasks"),
  task: (id: string) =>
    request<DemoTaskDetail>(`/api/tasks/${encodeURIComponent(id)}`),
  events: (id: string, cursor?: string) =>
    request<EventPage>(
      `/api/tasks/${encodeURIComponent(id)}/events?limit=3${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
    ),
  advanceDemo: (id: string, revision: number) =>
    request<DemoTaskDetail>(`/api/mock/tasks/${encodeURIComponent(id)}/advance`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_revision: revision }),
    }),
};
