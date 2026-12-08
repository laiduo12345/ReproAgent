import type { paths } from "./generated";
import type { DemoTask, EventPage } from "./demo";
export const isMock = import.meta.env.VITE_API_MODE === "mock";
async function get<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`请求失败（HTTP ${response.status}）`);
  return response.json() as Promise<T>;
}
type Health =
  paths["/api/health"]["get"]["responses"][200]["content"]["application/json"];
export const api = {
  health: () => get<Health>("/api/health"),
  tasks: () => get<DemoTask[]>("/api/tasks"),
  task: (id: string) => get<DemoTask>(`/api/tasks/${encodeURIComponent(id)}`),
  events: (id: string, cursor?: string) =>
    get<EventPage>(
      `/api/tasks/${encodeURIComponent(id)}/events?limit=3${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
    ),
};
