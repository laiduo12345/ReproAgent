import { http, HttpResponse } from "msw";
import type { Schema } from "../api/contracts";
import { demoActions, type DemoAction } from "../api/demo";
import {
  addMessage,
  advanceDemo,
  confirm,
  createTask,
  dashboardSummary,
  goalFor,
  listTasks,
  nextLiveEvent,
  planFor,
  reportFor,
  taskFor,
} from "./fixtures";
import { reportText, reproductionZip } from "./pandas";
import { controlTask, saveGoal, telemetryFor } from "./fixtures";
import type { GoalEdit } from "../api/preview";

const tasks = "*/api/tasks";
const task = `${tasks}/:id`;

function error(
  status: number,
  code: Schema["ApiErrorDetail"]["code"],
  message: string,
): Response {
  return HttpResponse.json<Schema["ApiError"]>(
    { detail: { code, message } },
    { status },
  );
}

const notFound = () => error(404, "not_found", "任务或所请求的资源不存在");
const invalidCursor = () => error(400, "invalid_cursor", "无法解析事件游标");

function invalid(
  location: "body" | "query",
  field: string,
  message: string,
): Response {
  return HttpResponse.json<Schema["HTTPValidationError"]>(
    { detail: [{ loc: [location, field], msg: message, type: "value_error" }] },
    { status: 422 },
  );
}

async function readBody<T>(request: Request): Promise<Partial<T> | null> {
  const value = await request.json().catch(() => null);
  return value && typeof value === "object" && !Array.isArray(value)
    ? value
    : null;
}

function isText(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isInteger(value: unknown, min: number): value is number {
  return (
    typeof value === "number" && Number.isSafeInteger(value) && value >= min
  );
}

function download(body: BodyInit, type: string, name: string) {
  return new HttpResponse(body, {
    headers: {
      "Content-Type": type,
      "Content-Disposition": `attachment; filename="${name}"`,
    },
  });
}

function confirmRoute(kind: "goal" | "plan") {
  return http.post(`${task}/${kind}/confirm`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<Schema["PlanConfirmationRequest"]>(request);
    const reviewed = input?.reviewed;
    const permitted =
      kind === "goal"
        ? ["reviewed", "expected_revision"]
        : ["reviewed", "expected_revision", "selected_candidate_ids"];
    if (
      !input ||
      Object.keys(input).some((key) => !permitted.includes(key)) ||
      !reviewed ||
      !isText(reviewed.object_id) ||
      !isInteger(reviewed.version, 1) ||
      typeof reviewed.content_hash !== "string" ||
      !/^[0-9a-f]{64}$/.test(reviewed.content_hash) ||
      !isInteger(input.expected_revision, 0)
    ) {
      return invalid(
        "body",
        "reviewed",
        "需要对象编号、版本、内容摘要及任务修订号",
      );
    }
    const body = { reviewed, expected_revision: input.expected_revision };
    const selected = input.selected_candidate_ids;
    if (
      kind === "plan" &&
      (!Array.isArray(selected) || !selected.length || !selected.every(isText))
    ) {
      return invalid(
        "body",
        "selected_candidate_ids",
        "至少需要一个候选方案编号",
      );
    }
    const result = confirm(
      current,
      kind,
      kind === "plan" ? { ...body, selected_candidate_ids: selected! } : body,
    );
    if (result === "stale_confirmation")
      return error(409, result, "版本或任务状态已更新，请重新审阅");
    if (result === "confirmation_conflict")
      return error(409, result, "当前阶段或所选方案无法确认");
    return HttpResponse.json<Schema["ConfirmationResponse"]>(result);
  });
}

export const handlers = [
  http.get("*/api/health", () =>
    HttpResponse.json<Schema["HealthResponse"]>({ status: "ok" }),
  ),
  http.get("*/api/dashboard/summary", () =>
    HttpResponse.json(dashboardSummary()),
  ),
  http.get(tasks, ({ request }) => {
    const query = new URL(request.url).searchParams;
    const search = query.get("search")?.toLowerCase();
    const status = query.get("status");
    const items = listTasks();
    if (search === "") return invalid("query", "search", "搜索内容不能为空");
    if (status !== null && !items.some((item) => item.status === status)) {
      return invalid("query", "status", "无效的任务状态");
    }
    return HttpResponse.json(
      items.filter(
        (item) =>
          (!status || item.status === status) &&
          (!search ||
            item.title.toLowerCase().includes(search) ||
            item.id.toLowerCase().includes(search)),
      ),
    );
  }),
  http.post(tasks, async ({ request }) => {
    const input = await readBody<Schema["TaskCreateRequest"]>(request);
    if (!input || (input.prompt != null && !isText(input.prompt))) {
      return invalid("body", "prompt", "请提供任务描述或空对象");
    }
    return HttpResponse.json(createTask(input), { status: 201 });
  }),
  http.get(task, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(current.detail) : notFound();
  }),
  http.get(`${task}/messages`, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(current.messages) : notFound();
  }),
  http.post(`${task}/messages`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<Schema["MessageCreateRequest"]>(request);
    if (!isText(input?.text)) return invalid("body", "text", "消息不能为空");
    const message = addMessage(current, "user", input.text);
    const explicit = /^确认目标\s+v(\d+)$/.exec(input.text.trim());
    if (explicit) {
      const goal = goalFor(current);
      if (!goal || goal.version !== Number(explicit[1]))
        return error(
          409,
          "stale_confirmation",
          "所确认的目标版本已变化，请重新审阅。",
        );
      const result = confirm(
        current,
        "goal",
        {
          reviewed: {
            object_id: goal.goal_id,
            version: goal.version,
            content_hash: goal.content_hash,
          },
          expected_revision: current.detail.revision,
        },
        "conversation",
      );
      if (typeof result === "string")
        return error(409, result, "当前目标无法确认，请重新审阅。");
      addMessage(
        current,
        "assistant",
        `已按对话确认冻结目标 v${goal.version}，进入研究（演示）。`,
      );
    }
    return HttpResponse.json(message, { status: 201 });
  }),
  http.post("*/api/mock/tasks/:id/goal", async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{ edit: GoalEdit; expected_revision: number }>(
      request,
    );
    if (input?.expected_revision !== current.detail.revision)
      return error(409, "stale_confirmation", "目标已变化，请重新读取。");
    if (
      current.detail.waiting_reason !== "confirm_goal" ||
      current.detail.goal_version
    )
      return error(409, "confirmation_conflict", "已冻结的目标不可编辑。");
    const edit = input.edit;
    if (
      !edit ||
      !isText(edit.goal?.value) ||
      !isText(edit.observed_behavior?.value) ||
      !isText(edit.expected_behavior?.value) ||
      !Array.isArray(edit.acceptance_criteria) ||
      !edit.acceptance_criteria.length ||
      !edit.acceptance_criteria.every((f) => isText(f.value)) ||
      !Array.isArray(edit.environment) ||
      !edit.budget ||
      !["specified", "auto_discover"].includes(edit.research_mode) ||
      (edit.research_mode === "specified" && !isText(edit.specified_solution))
    )
      return invalid("body", "edit", "目标、验收标准及指定方案不能为空。");
    for (const key of [
      "max_search_rounds",
      "max_iterations",
      "max_execution_ms",
      "max_tokens",
      "sandbox_ttl_ms",
    ] as const)
      if (
        !isInteger(
          edit.budget[key],
          key === "max_execution_ms" || key === "sandbox_ttl_ms" ? 1 : 0,
        )
      )
        return invalid(
          "body",
          "budget",
          "预算必须是有效整数，执行时限和 TTL 必须大于零。",
        );
    if (
      edit.budget.max_cost_usd_micros != null &&
      !isInteger(edit.budget.max_cost_usd_micros, 0)
    )
      return invalid("body", "budget", "费用上限不能为负。");
    const saved = await saveGoal(current, edit, input.expected_revision!);
    return saved
      ? HttpResponse.json(saved)
      : error(409, "stale_confirmation", "目标版本已变化，请重新审阅。");
  }),
  http.post("*/api/mock/tasks/:id/attachments", async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{ name: string; text: string; size: number }>(
      request,
    );
    if (
      !isText(input?.name) ||
      typeof input.text !== "string" ||
      !isInteger(input.size, 0) ||
      input.size > 1048576 ||
      new TextEncoder().encode(input.text).length > 1048576
    )
      return invalid("body", "file", "演示附件需要文本内容且不超过 1 MiB。");
    return HttpResponse.json(
      addMessage(
        current,
        "user",
        `附件：${input.name}（${input.size} bytes）\n${input.text}`,
      ),
      { status: 201 },
    );
  }),
  http.post("*/api/mock/tasks/:id/import-url", async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{ url: string }>(request);
    let url: URL;
    try {
      url = new URL(input?.url ?? "");
    } catch {
      return invalid("body", "url", "需要 HTTP(S) 公开链接。");
    }
    if (
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password
    )
      return invalid("body", "url", "需要不含凭据的 HTTP(S) 链接。");
    return HttpResponse.json(
      addMessage(
        current,
        "user",
        `导入公开链接（演示仅保存 URL，未检索）：${url.href}`,
      ),
      { status: 201 },
    );
  }),
  http.get("*/api/mock/tasks/:id/telemetry", ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(telemetryFor(current)) : notFound();
  }),
  http.post("*/api/mock/tasks/:id/control", async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{
      action: "pause" | "resume" | "cancel";
      expected_revision: number;
    }>(request);
    if (input?.expected_revision !== current.detail.revision)
      return error(409, "stale_confirmation", "任务状态已变化，请刷新。");
    if (!input.action || !["pause", "resume", "cancel"].includes(input.action))
      return invalid("body", "action", "无效操作。");
    const result = controlTask(current, input.action);
    return result
      ? HttpResponse.json(result)
      : error(409, "confirmation_conflict", "当前状态不能执行此操作。");
  }),
  http.get(`${task}/goal`, ({ params }) => {
    const current = taskFor(String(params.id));
    const goal = current && goalFor(current);
    return goal ? HttpResponse.json(goal) : notFound();
  }),
  confirmRoute("goal"),
  http.get(`${task}/plan`, ({ params }) => {
    const current = taskFor(String(params.id));
    const plan = current && planFor(current);
    return plan ? HttpResponse.json(plan) : notFound();
  }),
  confirmRoute("plan"),
  http.get(`${task}/progress`, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(current.progress) : notFound();
  }),
  http.get(`${task}/runs/:runId/report`, ({ params }) => {
    const current = taskFor(String(params.id));
    const report = current && reportFor(current);
    return report && report.run_id === params.runId
      ? HttpResponse.json(report)
      : notFound();
  }),
  http.get(`${task}/artifacts/:artifactId`, ({ params }) => {
    const current = taskFor(String(params.id));
    const report = current && reportFor(current);
    if (report && report.report.artifact_id === params.artifactId) {
      return download(
        reportText,
        "application/octet-stream",
        report.report.artifact_id,
      );
    }
    if (
      report?.reproduction_package &&
      report.reproduction_package.artifact_id === params.artifactId
    ) {
      return download(
        zipBytes(),
        "application/octet-stream",
        report.reproduction_package.artifact_id,
      );
    }
    return notFound();
  }),
  http.get(`${task}/runs/:runId/reproduction-package`, ({ params }) => {
    const current = taskFor(String(params.id));
    const report = current && reportFor(current);
    return report &&
      report.run_id === params.runId &&
      report.reproduction_package
      ? download(
          zipBytes(),
          "application/zip",
          report.reproduction_package.artifact_id,
        )
      : notFound();
  }),
  http.post("*/api/mock/tasks/:id/advance", async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{
      action: DemoAction;
      expected_revision: number;
    }>(request);
    if (
      !input?.action ||
      !Object.hasOwn(demoActions, input.action) ||
      !isInteger(input.expected_revision, 0)
    ) {
      return invalid("body", "action", "需要演示动作和任务修订号");
    }
    if (input.expected_revision !== current.detail.revision) {
      return error(409, "stale_confirmation", "演示步骤已改变，请重新审阅");
    }
    const next = advanceDemo(current, input.action);
    return next
      ? HttpResponse.json(next)
      : error(409, "confirmation_conflict", "当前阶段无法执行演示动作");
  }),
  http.get(`${task}/events`, ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const query = new URL(request.url).searchParams;
    const limit = Number(query.get("limit") ?? 50);
    if (!isInteger(limit, 1) || limit > 100)
      return invalid("query", "limit", "limit 应在 1 至 100 之间");
    const cursor = query.get("cursor");
    if (cursor === "") return invalid("query", "cursor", "游标不能为空");
    const after =
      cursor === null
        ? 0
        : current.events.find((event) => event.event_id === cursor)?.seq;
    if (after === undefined) return invalidCursor();
    const remaining = current.events.filter((event) => event.seq > after);
    const items = remaining.slice(0, limit);
    return HttpResponse.json<Schema["EventPage"]>({
      items,
      next_cursor: remaining.length > limit ? items[limit - 1].event_id : null,
    });
  }),
  http.get(`${task}/events/stream`, ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const afterSeq = new URL(request.url).searchParams.get("after_seq");
    const requested = Number(afterSeq ?? 0);
    if (afterSeq?.trim() === "" || !isInteger(requested, 0)) {
      return invalid("query", "after_seq", "需要非负序号");
    }
    const lastId = request.headers.get("last-event-id");
    const after =
      lastId === null
        ? requested
        : current.events.find((event) => event.event_id === lastId)?.seq;
    if (after === undefined) return invalidCursor();

    const encoder = new TextEncoder();
    let position = after;
    let cancelled = false;
    const stream = new ReadableStream({
      async pull(controller) {
        if (position >= (current.events.at(-1)?.seq ?? 0)) {
          await new Promise((resolve) => setTimeout(resolve, 350));
        }
        if (cancelled) return;
        const event = nextLiveEvent(current, position);
        if (!event) {
          controller.enqueue(encoder.encode("event: demo-end\ndata: {}\n\n"));
          controller.close();
          return;
        }
        position = event.seq;
        controller.enqueue(
          encoder.encode(
            `id: ${event.event_id}\ndata: ${JSON.stringify(event)}\n\n`,
          ),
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

function zipBytes() {
  return Uint8Array.from(atob(reproductionZip), (byte) => byte.charCodeAt(0));
}
