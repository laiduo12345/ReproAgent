import { http, HttpResponse } from "msw";
import {
  advanceFlow,
  eventsFor,
  listTasks,
  publishedThrough,
  publishEvent,
  taskFor,
} from "./fixtures";

function notFound() {
  return HttpResponse.json(
    { detail: { code: "not_found", message: "任务不存在" } },
    { status: 404 },
  );
}

function invalidCursor() {
  return HttpResponse.json(
    { detail: { code: "invalid_cursor", message: "无法解析事件游标" } },
    { status: 400 },
  );
}

export const handlers = [
  http.get("*/api/health", () => HttpResponse.json({ status: "ok" })),
  http.get("*/api/tasks", () => HttpResponse.json(listTasks())),
  http.get("*/api/tasks/:id", ({ params }) => {
    const task = taskFor(String(params.id));
    return task ? HttpResponse.json(task) : notFound();
  }),
  http.post("*/api/mock/tasks/:id/advance", async ({ params, request }) => {
    const id = String(params.id);
    if (!taskFor(id)) return notFound();
    const input = (await request.json().catch(() => null)) as {
      expected_revision?: unknown;
    } | null;
    const revision = input?.expected_revision;
    if (
      typeof revision !== "number" || !Number.isInteger(revision) || revision < 0
    )
      return HttpResponse.json({ detail: "无效的演示版本" }, { status: 400 });
    const next = advanceFlow(id, revision);
    return next
      ? HttpResponse.json(next)
      : HttpResponse.json({ detail: "演示步骤已改变或结束" }, { status: 409 });
  }),
  http.get("*/api/tasks/:id/events", ({ params, request }) => {
    const id = String(params.id);
    if (!taskFor(id)) return notFound();
    const query = new URL(request.url).searchParams;
    const limit = Number(query.get("limit") ?? 50);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100)
      return new HttpResponse(null, { status: 400 });
    const published = publishedThrough(id);
    const all = eventsFor(id).filter((event) => event.seq <= published);
    const cursor = query.get("cursor");
    const after = cursor === null
      ? 0
      : all.find((event) => event.event_id === cursor)?.seq;
    if (after === undefined) return invalidCursor();
    const remaining = all.filter((event) => event.seq > after);
    const items = remaining.slice(0, limit);
    return HttpResponse.json({
      items,
      next_cursor: remaining.length > limit ? items[limit - 1].event_id : null,
    });
  }),
  http.get("*/api/tasks/:id/events/stream", ({ params, request }) => {
    const id = String(params.id);
    if (!taskFor(id)) return notFound();
    const all = eventsFor(id);
    const published = publishedThrough(id);
    const lastId = request.headers.get("last-event-id");
    const after =
      lastId !== null
        ? all.find((event) => event.event_id === lastId && event.seq <= published)?.seq
        : Number(new URL(request.url).searchParams.get("after_seq") ?? 0);
    if (after === undefined || !Number.isInteger(after) || after < 0)
      return invalidCursor();

    const pending = all.filter((event) => event.seq > after);
    const encoder = new TextEncoder();
    let cancelled = false;
    const stream = new ReadableStream({
      async pull(controller) {
        const event = pending.shift();
        if (!event) {
          controller.enqueue(encoder.encode("event: demo-end\ndata: {}\n\n"));
          controller.close();
          return;
        }
        if (event.seq > published)
          await new Promise((resolve) => setTimeout(resolve, 500));
        if (cancelled) return;
        publishEvent(event);
        controller.enqueue(
          encoder.encode(`id: ${event.event_id}\ndata: ${JSON.stringify(event)}\n\n`),
        );
      },
      cancel() {
        cancelled = true;
      },
    });
    return new HttpResponse(stream, {
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
      },
    });
  }),
];
