// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { InputActivity, FrozenInputs } from "./PublicInputs";
import { PlanChanges } from "./PlanChanges";
import { api } from "./api/client";
import { samplePlan } from "./mocks/pandas";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("cancels the pending request in the current task without cancelling the task", async () => {
  const row = { key:"one", target:"sample.csv", purpose:"precision", source:"https://example.org/sample.csv",
    status:"fetching", transferred:1024, cancel:false, updated_at:1, error:"", elapsed_ms:0, disk_available:123456, sha256:"c".repeat(64), commit:"d".repeat(40) };
  const cancel = vi.spyOn(api, "cancelInput").mockResolvedValue({...row, status:"cancelled"});
  render(<QueryClientProvider client={new QueryClient()}>
    <InputActivity id="task" requests={[row, {...row, key:"done", status:"ready"}]}/>
  </QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByText(/公开材料/));
  expect(screen.getAllByTitle(row.commit)[0].textContent).toBe("Git commit " + "d".repeat(12));
  expect(document.body.textContent).not.toMatch(/开始时可用|SHA-256|c{64}|d{40}/);
  await user.click(screen.getByRole("button", {name:"取消获取"}));
  expect(cancel).toHaveBeenCalledWith("task", "one");
});

it("keeps the source and short commit while hiding snapshot and recipe hashes", async () => {
  const oracle = samplePlan("task").verification_oracle;
  const commit = "f".repeat(40);
  const archive = {artifact_id:"tree", size_bytes:10240, sha256:"a".repeat(64)};
  oracle.public_inputs = [{target:"src", source:"https://example.org/code", commit, requested_ref:"main",
    image:"scratch", parents:[], selected:true, purpose:"reproduce", file_count:9, unpacked_bytes:2048, recipe:archive, archive}];
  render(<FrozenInputs oracle={oracle}/>);
  await userEvent.click(screen.getByText(/src · 9/));
  expect(screen.getByTitle(commit).textContent).toContain(commit.slice(0, 12));
  expect(screen.getByText("https://example.org/code")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/SHA-256|a{64}|f{40}/);
});

it("flags a content-only change without printing digests or policy codes", () => {
  const before = samplePlan("task");
  before.verification_oracle.public_inputs = [{
    target:"src", source:"https://example.org/code", commit:"f".repeat(40), requested_ref:"main",
    image:"scratch", parents:[], selected:true, purpose:"reproduce", file_count:9, unpacked_bytes:2048,
    archive:{artifact_id:"tree", size_bytes:10240, sha256:"a".repeat(64)},
  }];
  const plan = structuredClone(before);
  plan.verification_oracle.public_inputs![0].archive.sha256 = "b".repeat(64);
  plan.verification_oracle.rules = [{ mode: "reference", input: "样本", basis: "逐行计算" }];
  plan.execution_scope.experiment = { identity:"container-root", version:3, sources:["pypi","debian-bookworm"],
    variables:[], max_bytes:2 ** 31, max_requests:10, max_seconds:60 };
  render(<PlanChanges id="task" before={before} plan={plan}/>);
  expect(screen.getByText(/内容已更新/).textContent).toContain("f".repeat(12));
  expect(screen.getByText(/PyPI .*Debian 系统包/)).toBeTruthy();
  expect(screen.getByText(/10 次 · 2 GiB · 60 秒/)).toBeTruthy();
  expect(screen.getByText("独立计算 · 样本 · 逐行计算")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/a{64}|b{64}|f{40}|reference|debian-bookworm/);
});
