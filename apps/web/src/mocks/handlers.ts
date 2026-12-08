import { http, HttpResponse } from "msw";
import { eventsFor, tasks } from "./fixtures";
export const handlers = [
  http.get("*/api/health", () => HttpResponse.json({ status: "ok" })),
  http.get("*/api/tasks", () => HttpResponse.json(tasks)),
  http.get("*/api/tasks/:id", ({ params }) => {
    const task = tasks.find((task) => task.id === params.id);
    return task
      ? HttpResponse.json(task)
      : HttpResponse.json({ detail: "任务不存在" }, { status: 404 });
  }),
  http.get("*/api/tasks/:id/events", ({ params, request }) => {
    if (!tasks.some((task) => task.id === params.id))
      return new HttpResponse(null, { status: 404 });
    const query = new URL(request.url).searchParams;
    const cursor = Number(query.get("cursor") ?? 0),
      limit = Number(query.get("limit") ?? 3);
    if (
      !Number.isInteger(cursor) ||
      cursor < 0 ||
      !Number.isInteger(limit) ||
      limit < 1 ||
      limit > 100
    )
      return new HttpResponse(null, { status: 400 });
    const all = eventsFor(String(params.id)),
      items = all.filter((event) => event.seq > cursor).slice(0, limit);
    const last = items.at(-1)?.seq ?? cursor;
    return HttpResponse.json({
      items,
      next_cursor: last < all.length ? String(last) : null,
    });
  }),
  http.get("*/api/tasks/:id/events/stream", ({ params, request }) => {
    if (!tasks.some((task) => task.id === params.id))
      return new HttpResponse(null, { status: 404 });
    const all = eventsFor(String(params.id)),
      lastId = request.headers.get("last-event-id");
    const after = lastId
      ? all.find((event) => event.event_id === lastId)?.seq
      : Number(new URL(request.url).searchParams.get("after_seq") ?? 0);
    if (after === undefined || !Number.isInteger(after) || after < 0)
      return new HttpResponse(null, { status: 400 });
    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        for (const event of all.filter((event) => event.seq > after))
          controller.enqueue(
            encoder.encode(
              `id: ${event.event_id}\ndata: ${JSON.stringify(event)}\n\n`,
            ),
          );
        controller.close();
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
