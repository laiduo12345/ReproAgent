// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Approvals } from "./Approvals";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { sampleGoal } from "./mocks/pandas";
import { listTasks, taskFor } from "./mocks/fixtures";
import { mountResource, useMockServer } from "./mocks/resource-test";

useMockServer();

const active = taskFor("demo-4")!.detail;
const request: Schema["Approval"] = {
  task_id: active.id, request_id: "req-1", source: "sandbox_operation", revision: active.revision,
  goal_version: active.goal_version, package_version: active.package_version, run_id: active.latest_run_id,
  status: "pending", reason: "核对本次读取", allowed_actions: ["allow", "deny"], artifacts: [], created_at: Date.now(),
};

it("asks once on request exhaustion, preserves the spent total and waits for an explicit decision", async () => {
  const user = userEvent.setup();
  const item: Schema["Approval"] = {
    ...request, source: "budget_exhausted", allowed_actions: ["extend", "deny"],
    request_budget: { used: 300, limit: 300, minimum: 301, restart: true },
    reason: "已用 300 / 300 次外发请求，额度不足。是否增加预算？",
  };
  const records = vi.spyOn(api, "approvals").mockResolvedValue([item]);
  const post = vi.spyOn(api, "decide");
  mountResource(<Approvals task={{...active, status: "WAITING_USER", waiting_reason: "budget_exhausted"}} />);
  await screen.findByText(item.reason);
  expect(screen.queryByLabelText("Token 上限")).toBeNull();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  await user.click(screen.getByLabelText("人工审批"));
  expect(screen.queryByRole("spinbutton")).toBeNull();
  expect(screen.queryByLabelText("决策理由")).toBeNull();
  expect(post).not.toHaveBeenCalled();
  const resolved: Schema["Approval"] = { ...item, status: "resolved", allowed_actions: [], decision: "extend" };
  records.mockResolvedValue([resolved]);
  post.mockResolvedValue(resolved);
  await user.click(screen.getByText("同意"));
  await screen.findByText("外发请求额度 · 已处理");
  expect(post).toHaveBeenCalledOnce();
  expect(post.mock.calls[0][2]).toMatchObject({action: "extend"});
  expect(post.mock.calls[0][2].request_limit).toBeUndefined();
  expect(post.mock.calls[0][2].limits).toBeUndefined();
});

it("offers an increase for a legacy task and never silently reruns it", async () => {
  const item: Schema["Approval"] = {
    ...request, source: "budget_exhausted", allowed_actions: ["extend"],
    request_budget: { used: 20, limit: 20, minimum: 21, restart: false },
  };
  vi.spyOn(api, "approvals").mockResolvedValue([item]);
  const post = vi.spyOn(api, "decide");
  mountResource(<Approvals task={{...active, status: "FAILED"}} />);
  expect(await screen.findByRole("button", {name: "同意"})).toBeTruthy();
  expect(screen.queryByText("追加并重新开始")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

async function openDecision(item: Schema["Approval"]) {
  const user = userEvent.setup();
  const records = vi.spyOn(api, "approvals").mockResolvedValue([item]);
  const view = mountResource(<Approvals task={active} />);
  await user.click(screen.getByLabelText("人工审批"));
  await screen.findByText(item.reason);
  return { user, records, view };
}

it("compares the requested scope to the exact frozen package and exposes evidence, never direct allow", async () => {
  const current = sampleGoal(active.id).budget;
  await openDecision({
    ...request, source: "plan_change", allowed_actions: ["request_revision", "deny"],
    requested_scope: { writable_paths: ["new.py"], setup_network_hosts: ["packages.example"],
      experiment: { identity:"container-root", version:3, sources:["pypi"], variables:[],
        max_requests:10, max_bytes:2 ** 29, max_seconds:20 } },
    current_budget: current, requested_budget: { ...current, max_tokens: 4321, max_record_bytes: 2 ** 31 },
    artifacts: [{ artifact_id: "reason.txt", size_bytes: 17, sha256: "a".repeat(64) }],
  });
  await screen.findByText("移除 · reproduce.py");
  expect(screen.queryByText(/任务修订|req-1/)).toBeNull();
  expect(screen.getByText("新增 · new.py")).toBeTruthy();
  expect(screen.getByText("新增 · packages.example")).toBeTruthy();
  expect(screen.getByText("4321")).toBeTruthy();
  expect(screen.getByText("现场证据 1")).toBeTruthy();
  expect(screen.queryByText(/reason\.txt/)).toBeNull();
  expect(screen.queryByText("允许本次")).toBeNull();
  expect(screen.getByText("资料包 v1 · 已冻结")).toBeTruthy();
  expect(screen.getByText(/PyPI 依赖源/)).toBeTruthy();
  expect(screen.getByText(/申请下载上限.*512 MiB/)).toBeTruthy();
  expect(screen.getByText("2,048")).toBeTruthy();
  expect(screen.getByRole("dialog").textContent).not.toMatch(/demo-4-plan|c{64}|2147483648/);
});

it("links a resolved decision to the precise resumed run without displaying its ID", async () => {
  const { user } = await openDecision({ ...request, status: "resolved", decision: "retry",
    source: "recovery_uncertain", resumed_run_id: "resumed-run" });
  const link = screen.getByRole("link", { name: "查看新运行" });
  expect(link.getAttribute("href")).toBe("/tasks/demo-4/report?run=resumed-run");
  expect(screen.getByRole("dialog").textContent).not.toContain("resumed-run");
  await user.click(link);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("expires a live prompt while open without relying on the next poll", async () => {
  const post = vi.spyOn(api, "decide");
  await openDecision({ ...request, expires_at: Date.now() + 350 });
  await screen.findByText(/沙箱操作 · 已过期/);
  expect(screen.queryByLabelText("决策理由")).toBeNull();
  expect(screen.queryByText("允许本次")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("does not duplicate an in-flight decision, reuses its ID after a lost response and reloads a competing decision", async () => {
  let reject!: (e: Error) => void;
  const post = vi.spyOn(api, "decide").mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
  const { user, records, view } = await openDecision(request);
  await user.type(screen.getByLabelText("决策理由"), "允许读取");
  await user.dblClick(screen.getByText("允许本次"));
  expect(post).toHaveBeenCalledOnce();
  reject(new Error("network"));
  await screen.findByRole("alert");
  await waitFor(() => expect(screen.getByText("允许本次").hasAttribute("disabled")).toBe(false));
  const resolved: Schema["Approval"] = { ...request, status: "resolved", allowed_actions: [],
    decision: "deny", decision_reason: "另一窗口拒绝" };
  records.mockResolvedValue([resolved]);
  post.mockRejectedValueOnce(new ApiRequestError("审批已处理。", 409));
  screen.getByText("允许本次").focus();
  await user.keyboard("{Enter}");
  await screen.findByText("拒绝 · 另一窗口拒绝");
  expect(post).toHaveBeenCalledTimes(2);
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
  expect(post.mock.calls[0][2]).toMatchObject({ action: "allow", command_id: expect.any(String) });
  view.unmount();
  mountResource(<Approvals task={active} />);
  await user.click(screen.getByLabelText("人工审批"));
  await screen.findByText("拒绝 · 另一窗口拒绝");
  expect(screen.queryByText("允许本次")).toBeNull();
});

it.each([["同意", "extend"], ["拒绝", "deny"]] as const)("resolves live quota with only %s", async (label, action) => {
  const item: Schema["Approval"] = { ...request, source: "budget_exhausted", current_budget: sampleGoal(active.id).budget,
    offer: { dimension: "tokens", previous: 50, proposed: 100, owner: "bound" },
    reason: "额度不足，是否继续？", allowed_actions: ["extend", "deny"] };
  const records = vi.spyOn(api, "approvals").mockResolvedValue([item]);
  const post = vi.spyOn(api, "decide");
  mountResource(<Approvals task={active} />);
  await screen.findByText(item.reason);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("spinbutton")).toBeNull();
  const resolved: Schema["Approval"] = { ...item, status: "resolved", decision: action, allowed_actions: [] };
  post.mockResolvedValue(resolved);
  records.mockResolvedValue([resolved]);
  await userEvent.setup().click(screen.getByRole("button", {name: label}));
  await waitFor(() => expect(post).toHaveBeenCalledOnce());
  expect(post.mock.calls[0][2]).toEqual({action, expected_revision: item.revision, command_id: expect.any(String)});
});

it.each([["重试", "retry"], ["放弃", "abandon"]] as const)("submits %s only for recovery", async (label, action) => {
  const item: Schema["Approval"] = { ...request, source: "recovery_uncertain", reason: "断点缺失 · job-17",
    allowed_actions: ["retry", "abandon"] };
  const { user, records } = await openDecision(item);
  const resolved: Schema["Approval"] = { ...item, status: "resolved", allowed_actions: [], decision: action };
  records.mockResolvedValue([resolved]);
  const post = vi.spyOn(api, "decide").mockResolvedValue(resolved);
  expect(screen.queryByText("允许本次")).toBeNull();
  await user.type(screen.getByLabelText("决策理由"), "已核对断点");
  await user.click(screen.getByText(label));
  await screen.findByText(/恢复决策 · 已处理/);
  expect(post.mock.calls[0][2]).toMatchObject({ action, reason: "已核对断点" });
});

it("keeps a request pending on Escape and sends a one-click budget decision with the observed version", async () => {
  const task = taskFor(listTasks().find((t) => t.waiting_reason === "budget_exhausted")!.id)!.detail;
  const user = userEvent.setup();
  const post = vi.spyOn(api, "decide");
  mountResource(<Approvals task={task} />);
  const open = () => user.click(screen.getByLabelText("人工审批"));
  await screen.findByText("同意");
  await user.keyboard("{Escape}");
  expect(post).not.toHaveBeenCalled();
  await open();
  expect(screen.queryByLabelText("决策理由")).toBeNull();
  await user.click(screen.getByText("拒绝"));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post.mock.calls[0][2]).toMatchObject({
    expected_revision: task.revision, action: "deny", command_id: expect.any(String),
  });
  await screen.findByText(/追加预算 · 已处理/);
});

it("continues only a pending URL admission once after approval", async () => {
  const item: Schema["Approval"] = {
    ...request, source: "budget_exhausted", allowed_actions: ["extend", "deny"],
    request_budget: { used: 1, limit: 1, minimum: 2, restart: false },
  };
  const list = vi.spyOn(api, "approvals").mockResolvedValue([item]);
  const fetch = vi.spyOn(window, "fetch")
    .mockResolvedValueOnce(Response.json({detail: {code: "request_limit_exceeded", message: "预算不足"}}, {status: 403}))
    .mockResolvedValueOnce(Response.json({message_id: "imported"}));
  const show = vi.fn((event: Event) => event.preventDefault());
  window.addEventListener("reproagent:budget", show);
  try {
    const pending = api.importUrl(active.id, "https://example.org/a");
    await waitFor(() => expect(show).toHaveBeenCalledOnce());
    expect(fetch).toHaveBeenCalledOnce();
    list.mockResolvedValue([{...item, status: "resolved", decision: "extend", allowed_actions: []}]);
    expect((await pending).message_id).toBe("imported");
    expect(fetch).toHaveBeenCalledTimes(2);
  } finally {
    fetch.mockRestore();
    window.removeEventListener("reproagent:budget", show);
  }
});
