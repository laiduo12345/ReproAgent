import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Box, ChevronLeft, ChevronRight, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { sandboxes, sandboxLabels as labels, type Retention, type Sandbox, type SandboxAction } from "./api/resources";
import { Button, EmptyState, ErrorNotice, Panel, Skeleton } from "./components";
import { resourceStop } from "./RunResources";
import { formatCPU, formatMemory, taskTitle } from "./display";
import { Dialog } from "./Dialog";

const pageSizes = [5, 10, 20];

function duration(ms: number) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((n) => String(n).padStart(2, "0")).join(":");
}

function canControl(row: Sandbox, now: number) {
  return !row.requested_action && Date.parse(row.ttl_expires_at) > now &&
    (row.status === "ACTIVE" || row.status === "READY" || row.status === "STOPPED");
}

function ResourceRow({ row, number, now, stale }: { row: Sandbox; number: number; now: number; stale: boolean }) {
  const client = useQueryClient();
  const [choice, setChoice] = useState<SandboxAction | null>(null);
  const [policy, setPolicy] = useState<Retention>(row.retention_policy);
  const control = useMutation({
    mutationFn: (action: SandboxAction) => sandboxes.control(row.sandbox_id, action, policy),
    retry: false,
    onSuccess: async (ack) => {
      await client.cancelQueries({ queryKey: ["sandboxes"] });
      client.setQueryData<Sandbox[]>(["sandboxes"], (list) =>
        list?.map((item) => item.sandbox_id === ack.sandbox_id ? ack : item));
    },
    onSettled: () => client.invalidateQueries({ queryKey: ["sandboxes"] }),
  });
  const pending = row.requested_action;
  const waiting = pending === "stop" ? "等待停止" : "等待释放";
  const delayed = row.action_requested_at !== null && now - Date.parse(row.action_requested_at) > 15_000;
  const allowed = canControl(row, now) && !stale && !control.isPending;
  const active = row.status === "ACTIVE" || row.status === "READY";
  const stopping = choice === "stop";
  const expiry = new Date(row.ttl_expires_at).toLocaleString("zh-CN", { hour12: false });
  const ttl = Date.parse(row.ttl_expires_at) - now;
  const { usage, quota } = row;
  const title = taskTitle({ title: row.task_title, id: row.task_id });
  const label = "沙箱 " + number + (row.started_at ? " · " + new Date(row.started_at).toLocaleString() + " 启动" : "");

  function choose(action: SandboxAction) {
    setPolicy(row.retention_policy);
    setChoice(action);
    control.reset();
  }
  return (
    <tr className="grid grid-cols-2 gap-3 border-t border-border px-4 py-4 first:border-t-0 @min-[880px]/resources:table-row">
      <td className="col-span-2 min-w-0 @min-[880px]/resources:py-3 @min-[880px]/resources:pl-4">
        <Link to={"/tasks/" + encodeURIComponent(row.task_id)}
          className="block max-w-60 truncate font-medium text-indigo-200 hover:underline" title={title}>
          {title}
        </Link>
        <span className="mt-1 block text-[11px] text-ink-muted">
          {label}
        </span>
      </td>
      <td>
        <span className={"inline-flex items-center gap-1.5 " + (pending || row.status === "EXPIRED"
          ? "text-amber-300" : active ? "text-emerald-300" : "text-ink-secondary")}>
          <span className="size-1.5 rounded-full bg-current" />{labels[row.status]}
        </span>
        {pending && <p role="status" className="mt-1 text-amber-200">{waiting}</p>}
        {row.cleanup === "ttl_expired" && <p className="text-ink-muted">到期自动回收</p>}
        {row.cleanup === "released" && <p className="text-ink-muted">手动释放</p>}
        {row.status === "STOPPED" && row.retention_policy === "retain_until_ttl" &&
          <p className="text-ink-secondary">保留至到期</p>}
        {(delayed || row.cleanup === "retry") && <p className="text-amber-200">回收尚未确认，请刷新核对</p>}
      </td>
      <td className="text-ink-secondary">
        <span className="block text-ink-muted @min-[880px]/resources:hidden">用量 / 配额</span>
        <p>CPU {formatCPU(usage?.cpu_millicores)} / {formatCPU(quota.cpu_millicores)} 核</p>
        <p>内存 {formatMemory(usage?.memory_bytes)} / {formatMemory(quota.memory_bytes)}</p>
        {quota.disk_bytes != null && <>
          <p>磁盘 {formatMemory(usage?.disk_bytes)} / {formatMemory(quota.disk_bytes)}</p>
          <p className="text-ink-secondary">{row.disk_mode === "hard" ? "容器磁盘强制限额" : "磁盘监控并停止"}</p>
          {row.peak && <p className="text-ink-secondary">峰值 {formatCPU(row.peak.cpu_millicores)} 核 · {formatMemory(row.peak.memory_bytes)} · {formatMemory(row.peak.disk_bytes)}</p>}
          {row.resource_stop && <p className="text-amber-200">{resourceStop(row.resource_stop)}</p>}
        </>}
        <p>进程 {usage?.pids ?? "—"} / {quota.pids ?? "—"}</p>
      </td>
      <td>
        <span className="block text-ink-muted @min-[880px]/resources:hidden">运行时长</span>
        {row.started_at === null || (!active && row.stopped_at === null)
          ? "—" : duration((row.stopped_at ? Date.parse(row.stopped_at) : now) - Date.parse(row.started_at))}
      </td>
      <td>
        <span className="block text-ink-muted @min-[880px]/resources:hidden">剩余保留时间</span>
        {row.status === "DESTROYED" ? "—" : ttl <= 0 ? "已到期" : duration(ttl)}
        <p className="mt-0.5 text-[11px] text-ink-muted">{expiry}</p>
      </td>
      <td className="col-span-2 @min-[880px]/resources:pr-4">
        <div className="flex justify-end gap-2">
          <Button size="sm" disabled={!allowed || !active} onClick={() => choose("stop")}>停止</Button>
          <Button size="sm" variant="danger" disabled={!allowed} onClick={() => choose("release")}>释放</Button>
        </div>
        {control.isError && <p className="mt-1 max-w-48 text-rose-300" role="alert">{control.error.message}</p>}
        {choice && (
          <Dialog title={stopping ? "停止沙箱" : "释放沙箱"} onDismiss={() => setChoice(null)}>
            <p className="wrap-anywhere">{title} · {label} · 到期时间 {expiry}</p>
            {stopping ? (
              <fieldset className="space-y-2 rounded-xl border border-border-strong p-4">
                <legend className="px-1 text-ink-secondary">停止后如何处理容器</legend>
                <label className="flex items-center gap-2">
                  <input type="radio" name="retention" checked={policy === "destroy_on_stop"}
                    onChange={() => setPolicy("destroy_on_stop")} />立即销毁，无法恢复
                </label>
                <label className="flex items-center gap-2">
                  <input type="radio" name="retention" checked={policy === "retain_until_ttl"}
                    onChange={() => setPolicy("retain_until_ttl")} />保留已停止的容器至 {expiry}
                </label>
              </fieldset>
            ) : (
              <p className="text-rose-200">停止负载并销毁容器，未归档的工作区内容将无法恢复。已发布的报告不受影响。</p>
            )}
            {!allowed && <p role="alert">状态已变化，请关闭后重新核对。</p>}
            <footer className="flex justify-end gap-2">
              <Button onClick={() => setChoice(null)}>取消</Button>
              <Button variant={stopping && policy === "retain_until_ttl" ? "primary" : "danger"}
                disabled={!allowed || (stopping && !active)}
                onClick={() => { setChoice(null); control.mutate(choice); }}>
                {stopping ? "确认停止" : "确认释放"}
              </Button>
            </footer>
          </Dialog>
        )}
      </td>
    </tr>
  );
}

export function SandboxPanel() {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["sandboxes"],
    queryFn: ({ signal }) => sandboxes.list(signal),
    retry: false,
    refetchInterval: ({ state }) => {
      if (state.status === "error") return false;
      if (state.data?.some((row) => row.requested_action)) return 800;
      return state.data?.some((row) => row.status !== "DESTROYED") ? 5000 : 15_000;
    },
  });
  const [now, setNow] = useState(Date.now);
  const [showDestroyed, setShowDestroyed] = useState(false);
  const [pageSize, setPageSize] = useState(pageSizes[0]);
  const [page, setPage] = useState(1);
  const tableRef = useRef<HTMLTableElement>(null);
  const previous = useRef(new Map<string, Sandbox["status"]>());
  useEffect(() => {
    if (!query.data) return;
    const changed = new Set<string>();
    for (const row of query.data) {
      const old = previous.current.get(row.sandbox_id);
      if (old !== row.status && (old || row.status !== "DESTROYED")) changed.add(row.task_id);
    }
    previous.current = new Map(query.data.map((row) => [row.sandbox_id, row.status]));
    if (changed.size) void client.invalidateQueries({ queryKey: ["dashboard"] });
    for (const id of changed) void client.invalidateQueries({ queryKey: ["task", id] });
  }, [client, query.data]);
  useEffect(() => {
    if (!query.data?.some((row) => row.status !== "DESTROYED")) return;
    let last = Date.now();
    const timer = window.setInterval(() => {
      const tick = Date.now();
      if (query.data.some((row) => Date.parse(row.ttl_expires_at) > last && Date.parse(row.ttl_expires_at) <= tick)) {
        void client.invalidateQueries({ queryKey: ["sandboxes"] });
      }
      last = tick;
      setNow(tick);
    }, 1000);
    return () => clearInterval(timer);
  }, [client, query.data]);

  const visible = useMemo(() => {
    const rows = query.data ?? [];
    // Keep the same sandbox number in the list and confirmation dialog across filters and pages.
    return rows.map((row, index) => ({ row, number: rows.length - index }))
      .filter(({ row }) => showDestroyed || row.status !== "DESTROYED");
  }, [query.data, showDestroyed]);
  const pageCount = Math.max(1, Math.ceil(visible.length / pageSize));
  // A refresh can remove the last visible sandbox on this page.
  if (page > pageCount) setPage(pageCount);
  const start = (page - 1) * pageSize;

  function changePage(next: number) {
    setPage(next);
    const table = tableRef.current;
    if (table && table.getBoundingClientRect().top < 0) table.scrollIntoView({ block: "start" });
  }

  const pagination = visible.length > pageSizes[0] && (
    <nav aria-label="沙箱分页" className="flex flex-wrap items-center justify-between gap-2 text-xs tabular-nums text-ink-secondary">
      <div className="flex w-full items-center justify-between gap-3 @min-[440px]/resources:w-auto">
        <span>共 {visible.length} 条</span>
        <select aria-label="每页沙箱数" value={pageSize}
          className="h-8 rounded-lg border border-border-strong bg-surface px-2 text-ink"
          onChange={(event) => {
            setPageSize(Number(event.target.value));
            changePage(1);
          }}>
          {pageSizes.map(size => <option key={size} value={size}>每页 {size} 条</option>)}
        </select>
      </div>
      <div className="flex w-full items-center justify-between gap-3 @min-[440px]/resources:w-auto">
        <Button size="sm" disabled={page === 1} onClick={() => changePage(page - 1)}>
          <ChevronLeft className="size-3.5" />上一页
        </Button>
        <span aria-live="polite">第 {page} / {pageCount} 页</span>
        <Button size="sm" disabled={page === pageCount} onClick={() => changePage(page + 1)}>
          下一页<ChevronRight className="size-3.5" />
        </Button>
      </div>
    </nav>
  );

  return (
    <Panel title="本地沙箱" icon={<Box className="size-4" />} accentBar noPadding
      className="@container/resources" footer={pagination}
      headerRight={<>
        <label className="flex cursor-pointer items-center gap-1.5 text-xs text-ink-secondary">
          <input type="checkbox" className="size-3.5 accent-indigo-400" checked={showDestroyed}
            onChange={(event) => {
              setShowDestroyed(event.target.checked);
              setPage(1);
            }} />
          显示已销毁
        </label>
        <Button size="sm" variant="ghost" disabled={query.isFetching} aria-label="刷新"
          onClick={() => void query.refetch()}>
          <RefreshCw className="size-3.5" /><span className="hidden @min-[320px]/resources:inline">刷新</span>
        </Button>
      </>}>
      {query.isError && <ErrorNotice message="沙箱状态读取失败。已暂停操作，请重新查询。" retry={() => void query.refetch()} />}
      {query.isPending && <Skeleton />}
      {query.data?.length === 0 && <EmptyState title="暂无本地沙箱" />}
      {query.data && query.data.length > 0 && visible.length === 0 && (
        <EmptyState title="暂无可显示的沙箱">勾选「显示已销毁」可查看 {query.data.length} 条历史记录。</EmptyState>
      )}
      {visible.length > 0 && (
        <table ref={tableRef} aria-label="沙箱列表" className="block w-full scroll-mt-16 text-left text-xs tabular-nums @min-[880px]/resources:table">
          <thead className="hidden bg-canvas/60 text-[11px] text-ink-secondary @min-[880px]/resources:table-header-group">
            <tr className="[&>th]:py-2.5 [&>th]:font-medium">
              <th className="pl-4">归属任务 / 沙箱</th><th>状态</th><th>用量 / 配额</th>
              <th>运行时长</th><th>剩余时间 / 到期时间</th><th className="pr-4 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="block @min-[880px]/resources:table-row-group">
            {visible.slice(start, start + pageSize).map(({ row, number }) => (
              <ResourceRow key={row.sandbox_id} number={number} row={row} now={now} stale={query.isError} />
            ))}
          </tbody>
        </table>
      )}
    </Panel>
  );
}
