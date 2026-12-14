import { useLayoutEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { type AskConsent, fetchOk, isMock } from "./api/client";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

export function useOutboundConsent(kind: "任务" | "连接测试", enabled = true) {
  const [notice, setNotice] = useState("");
  // A late challenge belongs to the original form, even after closing and reopening it.
  const session = useMemo(() => ({
    active: false, resolve: null as ((accepted: boolean) => void) | null,
  }), [enabled]);
  useLayoutEffect(() => {
    session.active = enabled;
    setNotice("");
    return () => {
      session.active = false;
      session.resolve?.(false);
      session.resolve = null;
    };
  }, [session, enabled]);

  const ask: AskConsent = (message) => new Promise((resolve) => {
    if (!session.active || session.resolve) return resolve(false);
    session.resolve = resolve;
    setNotice(message);
  });
  function finish(accepted: boolean) {
    session.resolve?.(accepted);
    session.resolve = null;
    setNotice("");
  }
  const consentDialog = notice && enabled ? (
    <Dialog title={kind + "外发授权"} onDismiss={() => finish(false)}>
      <div className="rounded-xl border border-border-strong bg-canvas p-4 leading-6 whitespace-pre-wrap wrap-anywhere">
        {notice}
      </div>
      <p className="text-xs text-ink-secondary">
        {isMock && "MSW 演示，实际不会外发。"}
        {kind === "任务" ? "请先移除敏感信息。授权仅适用于本任务的上述范围。" : "仅授权本次连接测试，不会创建任务或保存草稿。"}
      </p>
      <footer className="flex flex-wrap justify-end gap-2">
        <Button size="sm" onClick={() => finish(false)}>取消并返回</Button>
        <Button size="sm" variant="primary" onClick={() => finish(true)}>
          {kind === "任务" ? "同意并创建任务" : "同意并测试"}
        </Button>
      </footer>
    </Dialog>
  ) : null;
  return { ask, consentDialog };
}

// Provisional MSW projection until #46 publishes the read contract.
export type Grant = {
  scope: string; notice: string; at: string; used: number; limit: number;
};
export type ConsentRecord = { state: "offline" } | (Grant & {
  state: "active" | "mismatch" | "exhausted";
});

const status = {
  active: "授权范围有效",
  mismatch: "范围已变更。请恢复原配置继续，或新建任务重新授权。",
  exhausted: "请求额度已耗尽，后续外发已停止。",
};

export function ConsentHistory({ taskId }: { taskId: string }) {
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["consent", taskId],
    queryFn: async ({ signal }): Promise<ConsentRecord> =>
      (await fetchOk("/api/mock/tasks/" + encodeURIComponent(taskId) + "/consent", { signal })).json(),
    enabled: isMock && open,
    gcTime: 0,
    retry: false,
  });
  const record = query.data;
  return (
    <>
      <Button size="sm" variant="ghost" aria-label="外发授权" title="外发授权" onClick={() => setOpen(true)}>
        <ShieldCheck className="size-4" aria-hidden="true" />
        <span className="hidden @min-[950px]/task:inline">外发授权</span>
      </Button>
      {open && (
        <Dialog title="外发授权记录" onDismiss={() => setOpen(false)}>
          <p className="font-mono text-xs text-ink-secondary wrap-anywhere">{taskId}</p>
          {!isMock ? <p>当前 API 尚未提供授权记录查询。此处无法核实该任务的外发范围。</p>
            : query.isError ? <ErrorNotice message="未能读取授权记录。" retry={() => void query.refetch()} />
            : query.isFetching || !record ? <Skeleton />
            : record.state === "offline" ? <p>离线任务，无外发授权记录。</p> : (
              <>
                <p className={record.state === "active" ? "text-emerald-300" : "text-amber-200"}>
                  演示 · {status[record.state]}
                </p>
                <p className="whitespace-pre-wrap wrap-anywhere">{record.notice}</p>
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs text-ink-secondary tabular-nums">
                  <dt>确认时间</dt><dd>{new Date(record.at).toLocaleString("zh-CN")}</dd>
                  <dt>请求次数</dt><dd>{record.used} / {record.limit}</dd>
                  <dt>范围标识</dt><dd className="font-mono wrap-anywhere">{record.scope}</dd>
                </dl>
              </>
            )}
          {isMock && record && !query.isError && <Button size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>刷新记录</Button>}
        </Dialog>
      )}
    </>
  );
}
