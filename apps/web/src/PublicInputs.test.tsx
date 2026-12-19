// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { InputActivity, FrozenInputs } from "./PublicInputs";
import { api } from "./api/client";
import { samplePlan } from "./mocks/pandas";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("cancels the pending request in the current task without cancelling the task", async () => {
  const row = { key:"one", target:"sample.csv", purpose:"precision", source:"https://example.org/sample.csv",
    status:"fetching", transferred:1024, cancel:false, updated_at:1, error:"", elapsed_ms:0 };
  const cancel = vi.spyOn(api, "cancelInput").mockResolvedValue({...row, status:"cancelled"});
  render(<QueryClientProvider client={new QueryClient()}>
    <InputActivity id="task" requests={[row, {...row, key:"done", status:"ready"}]}/>
  </QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByText(/公开材料/));
  await user.click(screen.getByRole("button", {name:"取消获取"}));
  expect(cancel).toHaveBeenCalledWith("task", "one");
});

it("shows the frozen commit and content hash on review", async () => {
  const oracle = samplePlan("task").verification_oracle;
  const commit = "f".repeat(40);
  const archive = {artifact_id:"tree", size_bytes:10240, sha256:"a".repeat(64)};
  oracle.public_inputs = [{target:"src", source:"https://example.org/code", commit, requested_ref:"main",
    image:"scratch", parents:[], selected:true, purpose:"reproduce", file_count:9, unpacked_bytes:2048, archive}];
  render(<FrozenInputs oracle={oracle}/>);
  await userEvent.click(screen.getByText(/src · 9/));
  expect(screen.getByText("Git commit " + commit)).toBeTruthy();
  expect(screen.getByText("快照 SHA-256 " + archive.sha256)).toBeTruthy();
});
