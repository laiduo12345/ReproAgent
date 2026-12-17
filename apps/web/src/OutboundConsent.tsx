import { useLayoutEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { models } from "./api/catalog";
import { ShieldCheck } from "lucide-react";
import { api, type AskConsent, isMock } from "./api/client";
import type { Schema } from "./api/contracts";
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

export type Grant = Omit<Schema["OutboundGrant"], "state">;
export type ConsentRecord = Schema["OfflineConsent"] | Schema["OutboundGrant"];

export const consentStatus = {
  active: "授权范围有效",
  mismatch: "外发范围已变更，此任务已停止外发。请在对话底部重新选择模型并授权。",
  exhausted: "请求额度已耗尽，后续外发已停止。",
};

export function useTaskConsent(taskId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ["consent", taskId],
    queryFn: ({ signal }) => api.consent(taskId!, signal),
    enabled: enabled && !!taskId,
    gcTime: 0,
    retry: false,
  });
}

export function ConsentHistory({ taskId }: { taskId: string }) {
  const [open, setOpen] = useState(false);
  const query = useTaskConsent(taskId, open);
  const record = query.data;
  const selection = useQuery({
    queryKey: ["model-selection", taskId], queryFn: () => models.choices(taskId), retry: false,
    enabled: open && !!record && record.state !== "offline",
  });
  return (
    <>
      <Button size="sm" variant="ghost" aria-label="外发授权" title="外发授权" onClick={() => setOpen(true)}>
        <ShieldCheck className="size-4" aria-hidden="true" />
        <span className="hidden @min-[950px]/task:inline">外发授权</span>
      </Button>
      {open && (
        <Dialog title="外发授权记录" onDismiss={() => setOpen(false)}>
          <p className="font-mono text-xs text-ink-secondary wrap-anywhere">{taskId}</p>
          {query.isError ? <ErrorNotice message="未能读取授权记录。" retry={() => void query.refetch()} />
            : query.isFetching || !record ? <Skeleton />
            : record.state === "offline" ? <p>离线任务，无外发授权记录。</p> : (
              <>
                <p className={record.state === "active" ? "text-emerald-300" : "text-amber-200"}>
                  {isMock && "演示 · "}{consentStatus[record.state]}
                </p>
                <p className="whitespace-pre-wrap wrap-anywhere">{record.notice}</p>
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs text-ink-secondary tabular-nums">
                  <dt>确认时间</dt><dd>{new Date(record.at).toLocaleString("zh-CN")}</dd>
                  <dt>请求次数</dt><dd>{record.used} / {record.limit}</dd>
                  <dt>范围标识</dt><dd className="font-mono wrap-anywhere">{record.scope}</dd>
                </dl>
                {selection.data?.history.map((grant, index) => <details key={index}>
                  <summary className="cursor-pointer text-xs text-ink-secondary">
                    历史授权 · {new Date(grant.at).toLocaleString("zh-CN")}
                  </summary>
                  <p className="mt-2 whitespace-pre-wrap text-xs leading-5 wrap-anywhere">{grant.notice}</p>
                </details>)}
              </>
            )}
          {record && !query.isError && <Button size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>刷新记录</Button>}
        </Dialog>
      )}
    </>
  );
}
