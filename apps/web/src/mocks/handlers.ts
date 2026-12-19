import { defaultBudget } from "./model-settings";
import { catalogHandlers, initSelection, matchesSelection } from "./catalog";
import { settingsHandlers } from "./model-settings";
import { sandboxHandlers } from "./sandboxes";
import { consentFor, policy } from "./consent";
import { http, HttpResponse } from "msw";
import type { Schema } from "../api/contracts";
import { sameVersion } from "../api/report";
import { demoBudget } from "./budget";
import { demoActions, type DemoAction } from "../api/demo";
import {
  addMessage,
  advanceDemo,
  approvalFor,
  recordDecision,
  confirm,
  createTask,
  cloneMock,
  rerunMock,
  versionFor,
  mockControls,
  mockResources,
  controlMock,
  dashboardSummary,
  deleteTask,
  editMockGoal,
  goalFor,
  listTasks,
  nextLiveEvent,
  planFor,
  reviewMock,
  versionsMock,
  reportFor,
  runFor,
  taskFor,
} from "./fixtures";
import { reproductionZip } from "./pandas";

const tasks = "*/api/tasks";
const uploads = new Map<string, File>();
const task = `${tasks}/:id`;

function error(status: number, code: Schema["ApiErrorDetail"]["code"], message: string): Response {
  return HttpResponse.json<Schema["ApiError"]>({ detail: { code, message } }, { status });
}

const notFound = () => error(404, "not_found", "任务或所请求的资源不存在");
const invalidCursor = () => error(400, "invalid_cursor", "无法解析事件游标");

function invalid(location: "body" | "query", field: string, message: string): Response {
  return HttpResponse.json<Schema["HTTPValidationError"]>(
    { detail: [{ loc: [location, field], msg: message, type: "value_error" }] },
    { status: 422 },
  );
}

async function readBody<T>(request: Request): Promise<Partial<T> | null> {
  const value = await request.json().catch(() => null);
  return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}

function isText(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isInteger(value: unknown, min: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= min;
}

function download(body: BodyInit, type: string, name: string) {
  return new HttpResponse(body, {
    headers: { "Content-Type": type, "Content-Disposition": `attachment; filename="${name}"` },
  });
}

function confirmRoute(kind: "goal" | "plan") {
  return http.post(`${task}/${kind}/confirm`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<Schema["PlanConfirmationRequest"]>(request);
    const reviewed = input?.reviewed;
    const permitted = kind === "goal"
      ? ["reviewed", "expected_revision"]
      : ["reviewed", "expected_revision", "selected_candidate_ids"];
    if (!input || Object.keys(input).some((key) => !permitted.includes(key)) ||
        !reviewed || !isText(reviewed.object_id) || !isInteger(reviewed.version, 1) ||
        typeof reviewed.content_hash !== "string" || !/^[0-9a-f]{64}$/.test(reviewed.content_hash) ||
        !isInteger(input.expected_revision, 0)) {
      return invalid("body", "reviewed", "确认信息不完整，请重新打开审阅卡。");
    }
    const body = { reviewed, expected_revision: input.expected_revision };
    const selected = input.selected_candidate_ids;
    if (kind === "plan" && (!Array.isArray(selected) || !selected.length || !selected.every(isText))) {
      return invalid("body", "selected_candidate_ids", "至少需要一个候选方案编号");
    }
    const result = confirm(current, kind, kind === "plan" ? { ...body, selected_candidate_ids: selected! } : body);
    if (result === "stale_confirmation") return error(409, result, "版本或任务状态已更新，请重新审阅");
    if (result === "confirmation_conflict") return error(409, result, "当前阶段或所选方案无法确认");
    return HttpResponse.json<Schema["ConfirmationResponse"]>(result);
  });
}

function denied(id: string) {
  const record = consentFor(taskFor(id)?.grant);
  if (record.state === "mismatch" || record.state === "exhausted") {
    return error(403, "outbound_denied", record.state === "mismatch"
      ? "外发范围已变更，请恢复原配置或新建任务重新授权。" : "外发请求额度已耗尽。");
  }
}

type Receipt = Schema["CloneReceipt"] | Schema["RunReceipt"] | Schema["ResearchReceipt"];
const receipts = new Map<string, { request: string; receipt: Receipt }>();

function historyCommand(taskId: string, action: string, body: Schema["CloneCommand"] | Schema["RunReplay"] | Schema["ResearchFeedback"],
  apply: () => Response | Receipt) {
  const key = JSON.stringify([taskId, body.command_id]);
  const request = JSON.stringify([action, body]);
  const saved = receipts.get(key);
  if (saved && saved.request !== request) return error(409, "idempotency_conflict", "命令编号已用于其他请求。");
  const receipt = saved?.receipt ?? apply();
  if (receipt instanceof Response) return receipt;
  receipts.set(key, { request, receipt });
  return HttpResponse.json(receipt, { status: action === "feedback" ? 200 : 201 });
}

export const handlers = [
  ...sandboxHandlers,
  ...settingsHandlers,
  ...catalogHandlers,
  http.get("*/api/health", () => HttpResponse.json<Schema["HealthResponse"]>({ status: "ok" })),
  http.get("*/api/dashboard/summary", () => HttpResponse.json(dashboardSummary())),
  http.get(tasks, ({ request }) => {
    const query = new URL(request.url).searchParams;
    const search = query.get("search")?.toLowerCase();
    const status = query.get("status");
    const items = listTasks();
    if (search === "") return invalid("query", "search", "搜索内容不能为空");
    if (status !== null && !items.some((item) => item.status === status)) {
      return invalid("query", "status", "无效的任务状态");
    }
    return HttpResponse.json(items.filter((item) =>
      (!status || item.status === status) &&
      (!search || item.title.toLowerCase().includes(search) || item.id.toLowerCase().includes(search)),
    ));
  }),
  http.post(`${task}/clone`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const body = await request.json() as Schema["CloneCommand"];
    return historyCommand(current.detail.id, "clone", body, () => {
      const grant = policy();
      const scope = request.headers.get("X-ReproAgent-Consent");
      if (scope !== null && scope !== grant.scope) return error(403, "outbound_denied", "模型配置已变更。");
      if (body.expected_revision !== current.detail.revision) return error(409, "stale_revision", "请刷新任务。");
      const source = body.source_run_id ? versionFor(current, body.source_run_id) : current;
      if (!source || !sameVersion(body.goal_version, source.detail.goal_version) ||
          (body.source_run_id && !sameVersion(body.package_version, source.detail.package_version))) return notFound();
      return cloneMock(current, body, { ...grant, at: new Date().toISOString(), used: 0 });
    });
  }),
  http.post(`${task}/runs/:runId/rerun`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    const run = String(params.runId);
    const source = current && versionFor(current, run);
    if (!current || !source) return notFound();
    const body = await request.json() as Schema["RunReplay"];
    return historyCommand(current.detail.id, "rerun:" + run, body, () => {
      if (!sameVersion(body.package_version, source.detail.package_version)) return notFound();
      if (current.detail.revision !== body.expected_revision) return error(409, "stale_revision", "请刷新任务。");
      if (!["COMPLETED", "FAILED", "CANCELLED"].includes(current.detail.status) ||
          !sameVersion(body.package_version, current.detail.package_version))
        return error(409, "invalid_transition", "无法重跑。");
      return rerunMock(current, run);
    });
  }),
  http.post(tasks, async ({ request }) => {
    const input = await readBody<Schema["TaskCreateRequest"]>(request);
    if (!input || (input.prompt != null && !isText(input.prompt))) {
      return invalid("body", "prompt", "请提供任务描述或空对象");
    }
    const current = policy();
    const scope = request.headers.get("X-ReproAgent-Consent");
    if (scope !== null && scope !== current.scope) return error(403, "outbound_denied", "模型配置已变更。");
    if (input.expected_model_fingerprints && !matchesSelection(input))
      return error(409, "model_revision_conflict", "模型配置已变更，请重新选择模型后发送。");
    const created = createTask(input, {
      ...current, at: new Date().toISOString(), used: input.prompt ? 1 : 0,
    });
    initSelection(created.id, input.model_selection);
    return HttpResponse.json({ ...created, initial_message: taskFor(created.id)?.messages[0] ?? null,
      clarification_id: null }, { status: 201 });
  }),
  http.get("*/api/tasks/:id/consent", ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(consentFor(current.grant)) : notFound();
  }),
  ...(["cancel", "pause", "resume"] as const).map((action) => http.post(`${task}/${action}`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const body = await request.json() as Schema["CancelCommand"];
    if (current.detail.revision !== body.expected_revision) return error(409, "stale_revision", "任务已变化。");
    if (!mockControls(current).allowed_actions.includes(action)) return error(409, "invalid_transition", "操作不可用。");
    const result = controlMock(current, action, body.retention_policy);
    return HttpResponse.json(result, { status: result.controls.pending_action ? 202 : 200 });
  })),
  http.post("*/api/tasks/:id/*", ({ params }) => denied(String(params.id))),
  http.get(task, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json({ ...current.detail, controls: mockControls(current) }) : notFound();
  }),
  http.delete(task, ({ params }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const result = deleteTask(current);
    return result === "ok"
      ? new HttpResponse(null, { status: 204 })
      : error(409, result, "已确认目标的任务不可删除");
  }),
  http.get(`${task}/messages`, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(current.messages) : notFound();
  }),
  http.post(`${task}/uploads`, async ({ params, request }) => {
    const file = (await request.formData()).get("file");
    if (!(file instanceof File)) return invalid("body", "file", "请提供上传文件");
    const upload_id = crypto.randomUUID();
    uploads.set(params.id + "/" + upload_id, file);
    return HttpResponse.json({upload_id}, {status:201});
  }),
  http.post(`${task}/messages`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<Schema["MessageCreateRequest"]>(request);
    if (!isText(input?.text)) return invalid("body", "text", "消息不能为空");
    if (input.reviewed_goal) {
      const result = confirm(current, "goal", input.reviewed_goal);
      if (result === "stale_confirmation") return error(409, result, "版本或任务状态已更新，请重新审阅");
      if (result === "confirmation_conflict") return error(409, result, "当前阶段无法确认目标");
    }
    if (current.grant) current.grant.used++;
    const attachments = input.attachment_ids?.map(artifact_id => {
      const file = uploads.get(params.id + "/" + artifact_id)!;
      return { artifact_id, filename:file.name, size_bytes:file.size, sha256:"0".repeat(64) };
    });
    return HttpResponse.json(addMessage(current, "user", input.text, {attachments:attachments ?? []}), { status: 201 });
  }),
  http.post(`${task}/attachments`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const form = await request.formData();
    const file = form.get("file");
    const text = form.get("text");
    if (!(file instanceof File)) return invalid("body", "file", "请提供上传文件");
    if (current.grant) current.grant.used++;
    const caption = typeof text === "string" && text.trim() ? text.trim() : file.name;
    const message = addMessage(current, "user", caption, {
      attachments: [{
        artifact_id: `${current.detail.id}-att-${current.messages.length + 1}`,
        filename: file.name,
        size_bytes: file.size,
        sha256: "0".repeat(64),
      }],
    });
    uploads.set(params.id + "/" + message.attachments[0].artifact_id, file);
    return HttpResponse.json(message, { status: 201 });
  }),
  http.post(`${task}/imports`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{ url: string }>(request);
    if (!isText(input?.url) || !/^https:\/\//.test(input.url)) {
      return error(400, "unsupported_url", "请输入有效的公开 HTTPS 链接");
    }
    if (current.grant) current.grant.used++;
    const platform = input.url.startsWith("https://stackoverflow.com/") ? "stackoverflow" :
      input.url.startsWith("https://github.com/") ? "github" : "web";
    const message = addMessage(current, "user", `已导入公开讨论内容（Mock 演示）：${input.url}`, {
      source: {
        platform,
        kind: platform === "web" ? "page" : platform === "stackoverflow" ? "question" :
          input.url.includes("/pull/") ? "pull_request" : input.url.includes("/discussions/") ? "discussion" : "issue",
        url: input.url,
        title: "公开讨论导入（演示）",
      },
    });
    return HttpResponse.json(message, { status: 201 });
  }),
  http.get(`${task}/goal`, ({ params }) => {
    const current = taskFor(String(params.id));
    const goal = current && goalFor(current);
    return goal ? HttpResponse.json(goal) : notFound();
  }),
  http.patch(`${task}/goal`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current || !goalFor(current)) return notFound();
    const deniedEdit = denied(current.detail.id);
    if (deniedEdit) return deniedEdit;
    const body = await request.json() as Schema["GoalUpdateRequest"];
    if (current.detail.revision !== body.expected_revision)
      return error(409, "stale_confirmation", "版本已变化，请重新审阅。");
    if (current.detail.waiting_reason !== "confirm_goal" || (current.detail.goal_version && body.budget))
      return error(409, "confirmation_conflict", "不能修改已授权的内容。");
    if ((body.research_mode === "specified") !== isText(body.specified_solution))
      return invalid("body", "specified_solution", "指定模式需要核心方法。");
    return HttpResponse.json(editMockGoal(current, body));
  }),
  confirmRoute("goal"),
  http.get(`${task}/research/versions`, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(versionsMock(current)) : notFound();
  }),
  http.post(`${task}/research/feedback`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const body = await readBody<Schema["ResearchFeedback"]>(request);
    if (!body || !isText(body.command_id) || !isText(body.feedback) || body.feedback.length > 4000 ||
        !!body.draft_version === !!body.research_job_id || !Array.isArray(body.keep_candidate_ids) ||
        new Set(body.keep_candidate_ids).size !== body.keep_candidate_ids.length) {
      return invalid("body", "feedback", "请核对补充要求、保留项和审阅对象。");
    }
    const command = body as Schema["ResearchFeedback"];
    return historyCommand(current.detail.id, "feedback", command, () =>
      denied(current.detail.id) ?? reviewMock(current, command) ?? error(409, "stale_revision", "请重新审阅。"));
  }),
  http.get(`${task}/research-outcome`, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(current.outcome ?? null) : notFound();
  }),
  http.get(`${task}/resources`, ({params}) => {
    const current = taskFor(String(params.id));
    const values = current && mockResources(current);
    return values ? HttpResponse.json(values) : notFound();
  }),
  http.patch(`${task}/resources`, async ({params, request}) => {
    const current = taskFor(String(params.id));
    const body = await request.json() as Schema["ResourceUpdate"];
    const values = current && mockResources(current, body);
    return values ? HttpResponse.json(values) : error(409, "stale_revision", "方案已更新，请刷新。");
  }),
  http.get(`${task}/plan`, ({ params }) => {
    const current = taskFor(String(params.id));
    const plan = current && planFor(current);
    return plan ? HttpResponse.json(plan) : notFound();
  }),
  confirmRoute("plan"),
  http.get(`${task}/approvals`, ({ params }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const item = approvalFor(current);
    return HttpResponse.json([...(item ? [item] : []), ...(current.decisions ?? [])]);
  }),
  http.post(`${task}/approvals/:requestId/decision`, async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const body = await request.json() as Schema["DecisionInput"];
    const item = approvalFor(current);
    if (!item || params.requestId !== item.request_id || body.expected_revision !== item.revision)
      return error(409, "approval_resolved", "审批已处理。");
    if (!item.allowed_actions.includes(body.action) || (item.source !== "budget_exhausted" && !body.reason?.trim())) return invalid("body", "action", "无效决议");
    return HttpResponse.json(recordDecision(current, item, body));
  }),
  http.get(`${task}/progress`, ({ params }) => {
    const current = taskFor(String(params.id));
    return current ? HttpResponse.json(current.progress) : notFound();
  }),
  http.get(`${task}/budget`, ({ params, request }) => {
    const current = taskFor(String(params.id));
    const run_id = new URL(request.url).searchParams.get("run_id");
    if (!current || (run_id && !versionFor(current, run_id))) return notFound();
    const limits = current.budget ?? defaultBudget();
    if (current.detail.id === "demo-8") {
      const finished = [current, ...current.earlier ?? []]
        .filter(item => item.detail.status === "COMPLETED").map(item => item.detail.latest_run_id!);
      return HttpResponse.json(demoBudget(limits, finished.reverse(), run_id));
    }
    const empty = { record_bytes: 0, search_rounds: 0, iterations: 0, execution_ms: 0, tokens: 0, cost_usd_micros: 0 };
    return HttpResponse.json({ task_id: current.detail.id, run_id, limits, used: empty, reserved: empty,
      remaining: { record_bytes: limits.max_record_bytes ?? 2 ** 30, search_rounds: limits.max_search_rounds, iterations: limits.max_iterations,
        execution_ms: limits.max_execution_ms, tokens: limits.max_tokens, cost_usd_micros: limits.max_cost_usd_micros ?? null },
      exhausted: [], charges: [],
    } satisfies Schema["TaskBudget"]);
  }),
  http.get(`${task}/runs`, async ({ params }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const runs = await Promise.all([current, ...current.earlier ?? []].map(runFor));
    return HttpResponse.json(runs.flatMap(run => {
      if (!run) return [];
      const { candidates, source_evidence, verification, attempts, artifacts, ...summary } = run;
      return [summary];
    }));
  }),
  http.get(`${task}/runs/:runId`, async ({ params }) => {
    const current = taskFor(String(params.id));
    const version = current && versionFor(current, String(params.runId));
    const run = version && await runFor(version);
    return run && run.run_id === params.runId ? HttpResponse.json(run) : notFound();
  }),
  http.get(`${task}/runs/:runId/report`, async ({ params }) => {
    const current = taskFor(String(params.id));
    const version = current && versionFor(current, String(params.runId));
    const report = version && (await reportFor(version))?.response;
    return report && report.run_id === params.runId ? HttpResponse.json(report) : notFound();
  }),
  http.get(`${task}/artifacts/:artifactId`, async ({ params }) => {
    const current = taskFor(String(params.id));
    const id = String(params.artifactId);
    const upload = uploads.get(params.id + "/" + id);
    if (upload) return download(upload, "application/octet-stream", upload.name);
    const bundles = current ? await Promise.all([current, ...current.earlier ?? []].map(reportFor)) : [];
    const bundle = bundles.find(b => b?.files.has(id) || b?.response.reproduction_package?.artifact_id === id);
    const report = bundle?.response;
    const file = bundle?.files.get(id);
    if (file) return download(file, "application/octet-stream", id);
    if (report?.reproduction_package && report.reproduction_package.artifact_id === params.artifactId) {
      return download(zipBytes(), "application/octet-stream", report.reproduction_package.artifact_id);
    }
    return notFound();
  }),
  http.get(`${task}/runs/:runId/reproduction-package`, async ({ params }) => {
    const current = taskFor(String(params.id));
    const version = current && versionFor(current, String(params.runId));
    const report = version && (await reportFor(version))?.response;
    return report && report.run_id === params.runId && report.reproduction_package
      ? download(zipBytes(), "application/zip", report.reproduction_package.artifact_id)
      : notFound();
  }),
  http.post("*/api/mock/tasks/:id/advance", async ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const input = await readBody<{ action: DemoAction; expected_revision: number }>(request);
    if (!input?.action || !Object.hasOwn(demoActions, input.action) || !isInteger(input.expected_revision, 0)) {
      return invalid("body", "action", "请刷新页面后重新操作。");
    }
    if (input.expected_revision !== current.detail.revision) {
      return error(409, "stale_confirmation", "演示步骤已改变，请重新审阅");
    }
    if (input.action === "prepare_goal" || input.action === "prepare_plan") {
      const refusal = denied(current.detail.id);
      if (refusal) return refusal;
      if (current.grant) current.grant.used++;
    }
    const next = await advanceDemo(current, input.action);
    return next ? HttpResponse.json(next) : error(409, "confirmation_conflict", "当前阶段无法执行演示动作");
  }),
  http.get(`${task}/events`, ({ params, request }) => {
    const current = taskFor(String(params.id));
    if (!current) return notFound();
    const query = new URL(request.url).searchParams;
    const limit = Number(query.get("limit") ?? 50);
    if (!isInteger(limit, 1) || limit > 100) return invalid("query", "limit", "limit 应在 1 至 100 之间");
    const cursor = query.get("cursor");
    if (cursor === "") return invalid("query", "cursor", "游标不能为空");
    const after = cursor === null ? 0 : current.events.find((event) => event.event_id === cursor)?.seq;
    if (after === undefined) return invalidCursor();
    const remaining = current.events.filter((event) => event.seq > after);
    const items = remaining.slice(0, limit);
    return HttpResponse.json<Schema["EventPage"]>({
      items, next_cursor: remaining.length > limit ? items[limit - 1].event_id : null,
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
    const after = lastId === null ? requested : current.events.find((event) => event.event_id === lastId)?.seq;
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
        const event = await nextLiveEvent(current, position);
        if (cancelled) return;
        if (request.signal.aborted) return controller.close();
        if (!event) {
          if (["COMPLETED", "FAILED", "CANCELLED"].includes(current.detail.status)) controller.close();
          else controller.enqueue(encoder.encode(": heartbeat\n\n"));
          return;
        }
        position = event.seq;
        controller.enqueue(encoder.encode(`id: ${event.event_id}\ndata: ${JSON.stringify(event)}\n\n`));
      },
      cancel() {
        cancelled = true;
      },
    });
    return new HttpResponse(stream, {
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
    });
  }),
];

function zipBytes() {
  return Uint8Array.from(atob(reproductionZip), (byte) => byte.charCodeAt(0));
}
