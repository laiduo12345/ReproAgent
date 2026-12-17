import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { models } from "./api/catalog";
import { ShieldCheck } from "lucide-react";
import { api, isMock } from "./api/client";
import type { Schema } from "./api/contracts";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

// Old records contain the original question. The original text is part of the stored scope hash.
const recordText = (notice: string) => notice.replace(/是否允许本任务按以上范围发送数据？$/, "");

export type Grant = Omit<Schema["OutboundGrant"], "state">;
export type ConsentRecord = Schema["OfflineConsent"] | Schema["OutboundGrant"];

export const consentStatus = {
  active: "授权范围有效",
  mismatch: "外发范围已变更，此任务已停止外发。请在对话底部重新选择模型。",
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
      <Button size="sm" variant="ghost" aria-label="外发记录" title="外发记录" onClick={() => setOpen(true)}>
        <ShieldCheck className="size-4" aria-hidden="true" />
        <span className="hidden @min-[950px]/task:inline">外发记录</span>
      </Button>
      {open && (
        <Dialog title="外发记录" onDismiss={() => setOpen(false)}>
          <p className="font-mono text-xs text-ink-secondary wrap-anywhere">{taskId}</p>
          {query.isError ? <ErrorNotice message="未能读取授权记录。" retry={() => void query.refetch()} />
            : query.isFetching || !record ? <Skeleton />
            : record.state === "offline" ? <p>离线任务，无外发授权记录。</p> : (
              <>
                <p className={record.state === "active" ? "text-emerald-300" : "text-amber-200"}>
                  {isMock && "演示 · "}{consentStatus[record.state]}
                </p>
                <p className="whitespace-pre-wrap wrap-anywhere">{recordText(record.notice)}</p>
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs text-ink-secondary tabular-nums">
                  <dt>记录时间</dt><dd>{new Date(record.at).toLocaleString("zh-CN")}</dd>
                  <dt>请求次数</dt><dd>{record.used} / {record.limit}</dd>
                  <dt>范围标识</dt><dd className="font-mono wrap-anywhere">{record.scope}</dd>
                </dl>
                {selection.data?.history.map((grant, index) => <details key={index}>
                  <summary className="cursor-pointer text-xs text-ink-secondary">
                    历史授权 · {new Date(grant.at).toLocaleString("zh-CN")}
                  </summary>
                  <p className="mt-2 whitespace-pre-wrap text-xs leading-5 wrap-anywhere">{recordText(grant.notice)}</p>
                </details>)}
              </>
            )}
          {record && !query.isError && <Button size="sm" disabled={query.isFetching} onClick={() => void query.refetch()}>刷新记录</Button>}
        </Dialog>
      )}
    </>
  );
}
