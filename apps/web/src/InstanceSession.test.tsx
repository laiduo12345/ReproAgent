// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AccessSettings, InstanceSession } from "./InstanceSession";
import { authorized, expired, localKey, sessionRequest } from "./api/session";

const grant = { mode: "password", instance_id: "one", expires: 10000, csrf: "nonce" };

afterEach(() => {
  cleanup();
  expired();
  vi.unstubAllGlobals();
});

it("opens the requested workspace only after login and clears task data on logout", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response("", { status: 401 }))
    .mockResolvedValueOnce(Response.json(grant))
    .mockResolvedValueOnce(Response.json({ signed_out: true }));
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient();
  const user = userEvent.setup();
  render(<QueryClientProvider client={client}>
    <InstanceSession><AccessSettings /></InstanceSession>
  </QueryClientProvider>);
  expect(screen.queryByText("退出登录")).toBeNull();
  await user.type(await screen.findByLabelText("实例密码"), "test-password");
  await user.click(screen.getByText("进入工作台"));
  const logout = await screen.findByText("退出登录");
  client.setQueryData(["tasks"], ["private"]);
  expect(localKey("draft")).toBe("one:draft");
  await user.click(logout);
  await screen.findByLabelText("实例密码");
  expect(client.getQueryData(["tasks"])).toBeUndefined();
  expect(fetch.mock.calls[2][1].headers.get("X-CSRF-Token")).toBe("nonce");
});

it("uses the new CSRF token after a password change and preserves upload headers", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json(grant))
    .mockResolvedValueOnce(Response.json({ ...grant, csrf: "next" }));
  vi.stubGlobal("fetch", fetch);
  await sessionRequest("GET");
  await sessionRequest("PUT", { password: "old", new_password: "replacement" });
  expect(fetch.mock.calls[1][0]).toBe("/api/settings/access-password");
  expect(fetch.mock.calls[1][1].headers.get("X-CSRF-Token")).toBe("nonce");
  const write = authorized({ method: "POST", headers: { "X-Submission-ID": "submission" } });
  expect(new Headers(write?.headers).get("X-CSRF-Token")).toBe("next");
  expect(new Headers(write?.headers).get("X-Submission-ID")).toBe("submission");
  expect(authorized({ method: "GET" })?.headers).toBeUndefined();
});
