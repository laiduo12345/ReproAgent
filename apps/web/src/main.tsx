import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import { App } from "./App";
import { InstanceSession } from "./InstanceSession";
import "./styles.css";
async function start() {
  if (import.meta.env.VITE_API_MODE === "mock") {
    const { worker } = await import("./mocks/browser");
    await worker.start({ quiet: true, onUnhandledFrame: "bypass" });
  }
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <QueryClientProvider client={new QueryClient()}>
        <BrowserRouter>
          {import.meta.env.VITE_API_MODE === "mock" ? <App /> : <InstanceSession><App /></InstanceSession>}
        </BrowserRouter>
      </QueryClientProvider>
    </StrictMode>,
  );
}
void start().catch((error: unknown) => {
  console.error(error);
  document.getElementById("root")!.textContent =
    "工作台启动失败，请检查控制台并刷新页面。";
});
