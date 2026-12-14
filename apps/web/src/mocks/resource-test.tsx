import { afterAll, afterEach, beforeAll, vi } from "vitest";
import { cleanup, render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { setupServer } from "msw/node";
import type { ReactNode } from "react";
import { handlers } from "./handlers";
import { installTestDialog } from "./dialog-test";

export function useMockServer() {
  const server = setupServer(...handlers);
  beforeAll(() => {
    installTestDialog();
    server.listen({ onUnhandledFrame: "error" });
    const intercepted = globalThis.fetch;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
      intercepted(typeof input === "string" ? new URL(input, "http://localhost") : input, init));
  });
  afterEach(() => {
    cleanup();
    server.resetHandlers();
    vi.restoreAllMocks();
  });
  afterAll(() => {
    server.close();
    vi.unstubAllGlobals();
  });
  return server;
}

export function mountResource(element: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{element}</MemoryRouter>
    </QueryClientProvider>,
  );
  return { client, ...view };
}
