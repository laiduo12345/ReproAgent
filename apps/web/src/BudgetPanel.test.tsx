// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "./api/client";
import { settings } from "./api/model-settings";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { BudgetPanel } from "./BudgetPanel";

useMockServer();

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

it("freezes the task defaults at creation and distinguishes zero from no cost ceiling", async () => {
  const before = await settings.defaults();
  expect(before.resources).toEqual({ cpu_millicores: 2000, memory_bytes: 4 * 2 ** 30, disk_bytes: 20 * 2 ** 30 });
  expect(before.budget).toEqual({
    max_search_rounds: 100, max_iterations: 300, max_execution_ms: 21_600_000,
    sandbox_ttl_ms: 21_600_000, max_record_bytes: 2 ** 31, max_tokens: 100_000_000, max_cost_usd_micros: null,
  });
  const task = await api.createTask({});
  const user = userEvent.setup();
  mountResource(<BudgetPanel />);
  await screen.findByText("保存默认配额");
  expect((screen.getByLabelText("执行时限（秒）") as HTMLInputElement).value).toBe("21600");
  expect((screen.getByLabelText("沙箱保留时长（秒）") as HTMLInputElement).value).toBe("21600");
  expect((screen.getByLabelText("费用上限（美元）") as HTMLInputElement).value).toBe("");
  change("CPU", "1.375");
  change("内存单位", "MiB");
  expect((screen.getByLabelText("内存") as HTMLInputElement).value).toBe("4096");
  change("内存", "1536");
  change("磁盘", "12");
  change("执行时限（秒）", "1.009");
  change("费用上限（美元）", "0");
  change("Token 上限", "0");
  change("搜索轮次", "4");
  await user.click(screen.getByText("保存默认配额"));
  expect((await screen.findByRole("status")).textContent).toBe("已保存");
  expect((await settings.defaults()).resources).toEqual({
    cpu_millicores: 1375, memory_bytes: 1536 * 2 ** 20, disk_bytes: 12 * 2 ** 30,
  });
  const next = await api.createTask({});
  for (const id of [task.id, next.id]) await api.advanceDemo(id, "prepare_goal", 0);
  expect((await api.goal(task.id)).budget).toEqual(before.budget);
  expect((await api.goal(next.id)).budget).toMatchObject({
    max_tokens: 0, max_cost_usd_micros: 0, max_execution_ms: 1009, max_search_rounds: 4,
  });
  change("费用上限（美元）", "0.000001");
  await user.click(screen.getByText("保存默认配额"));
  await waitFor(async () => expect((await settings.defaults()).budget.max_cost_usd_micros).toBe(1));
  expect((await screen.findByRole("status")).textContent).toBe("已保存");
  change("费用上限（美元）", "");
  await user.click(screen.getByText("保存默认配额"));
  await waitFor(async () => expect((await settings.defaults()).budget.max_cost_usd_micros).toBeNull());
});

it.each([
  ["CPU", "0.0001"], ["内存", "-1"], ["磁盘", "0"],
  ["迭代次数", "-1"], ["Token 上限", "1.5"], ["执行时限（秒）", "0"],
  ["沙箱保留时长（秒）", "0.0001"], ["费用上限（美元）", "0.0000001"],
])("rejects invalid %s without saving", async (field, value) => {
  const save = vi.spyOn(settings, "saveDefaults");
  mountResource(<BudgetPanel />);
  await screen.findByText("保存默认配额");
  change(field, value);
  await userEvent.click(screen.getByText("保存默认配额"));
  expect(screen.getByRole("alert").textContent).toContain(field);
  expect(save).not.toHaveBeenCalled();
});

it("does not overwrite a newer budget from another tab", async () => {
  const before = await settings.defaults();
  mountResource(<BudgetPanel />);
  await screen.findByText("保存默认配额");
  change("搜索轮次", "42");
  await settings.saveDefaults(before.revision, { ...before.budget, max_search_rounds: 7 });
  await userEvent.click(screen.getByText("保存默认配额"));
  await screen.findByText(/配额已变化/);
  expect(screen.getByText("保存默认配额").hasAttribute("disabled")).toBe(true);
  await userEvent.click(screen.getByText("重试"));
  await screen.findByDisplayValue("7");
  expect((await settings.defaults()).revision).toBe(before.revision + 1);
});
