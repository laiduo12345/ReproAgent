import { requestId } from "./lan";
import { useEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronRight, Settings2 } from "lucide-react";
import { Link } from "react-router-dom";
import { models, type Selection } from "./api/catalog";
import type { Role } from "./api/model-settings";

type Choices = Partial<Record<Role, string>>;
const label = { research: "Research Agent", execution: "Execution Agent" };

export function useModelSelection(id?: string) {
  const client = useQueryClient();
  const key = ["model-selection", id];
  const query = useQuery({ queryKey: key, queryFn: () => models.choices(id), retry: false });
  const [picks, setPicks] = useState<Choices>({});
  const [error, setError] = useState("");
  const queued = useRef<Partial<Record<Role, { model_id: string; fingerprint: string }>>>({});
  const writing = useRef<Promise<void> | null>(null);
  const failed = useRef(false);

  function choose(role: Role, value: string) {
    const initial = query.data;
    const target = initial?.models.find(m => m.id === value)?.targets[role];
    if (!initial || !target) return;
    setPicks(prev => ({ ...prev, [role]: value }));
    if (!id) return;
    queued.current[role] = { model_id: value, fingerprint: target.fingerprint };
    if (writing.current) return;
    setError("");
    failed.current = false;
    const taskId = id;
    async function drain(current: Selection) {
      while (Object.keys(queued.current).length) {
        const role = Object.keys(queued.current)[0] as Role;
        const { model_id, fingerprint } = queued.current[role]!;
        delete queued.current[role];
        const option = current.models.find(m => m.id === model_id)?.targets[role];
        // The previous response refreshes the consent scope. Never accept a changed target on the user's behalf.
        if (!option?.scope || option.fingerprint !== fingerprint) throw new Error("模型配置已变化，请重新选择。");
        const revision = current.revision;
        current = await models.switch(taskId, {
          command_id: requestId(), expected_selection_revision: current.revision, role, model_id,
        }, option.scope);
        if (current.revision !== revision + 1 || current.selected[role] !== model_id) {
          throw new Error("任务模型已在其他窗口变更，请核对后重新选择。");
        }
        await client.cancelQueries({ queryKey: key });
        client.setQueryData(key, current);
      }
      void client.invalidateQueries({ queryKey: ["consent", taskId] });
    }
    writing.current = drain(initial).catch((e: Error) => {
      failed.current = true;
      queued.current = {};
      setError(e.message);
      void query.refetch();
    }).finally(() => {
      writing.current = null;
      setPicks({});
    });
  }

  return {
    query, picks, choose, error,
    fingerprints() {
      // Bind the first send to both models displayed when the user submitted the draft.
      const data = query.data;
      if (!data || data.offline) return undefined;
      const fingerprint = (role: Role) => {
        const selected = picks[role] ?? data.selected[role];
        const target = data.models.find(m => m.id === selected)?.targets[role];
        if (!target) throw new Error("模型配置已变化，请重新选择模型。");
        return target.fingerprint;
      };
      return { research: fingerprint("research"), execution: fingerprint("execution") };
    },
    async beforeSend() {
      while (writing.current) await writing.current;
      if (failed.current) throw new Error("模型切换失败，请重新选择后发送。");
      const current = client.getQueryData<Selection>(key);
      if (current && !current.offline) {
        const missing = (["research", "execution"] as const).filter(r => !current.valid[r] && (id || !picks[r]));
        if (missing.length) throw new Error("请先选择 " + missing.map(r => label[r]).join("、") + " 的模型。");
      }
    },
  };
}

export function ModelPicker({ selection, activeRole, input, disabled }: {
  selection: ReturnType<typeof useModelSelection>;
  activeRole: Role;
  input: RefObject<HTMLTextAreaElement | null>;
  disabled?: boolean;
}) {
  const { query, picks, choose, error } = selection;
  const { data } = query;
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [role, setRole] = useState<Role>(activeRole);
  const [position, setPosition] = useState<React.CSSProperties>();
  const other = role === "research" ? "execution" : "research";
  const selected = (r: Role) => picks[r] || (data?.valid[r] && data.selected[r]);
  const name = (r: Role) => data?.models.find(m => m.id === selected(r))?.name;
  const open = !!position;
  function close() { setPosition(undefined); }
  function toggle() {
    if (open) return close();
    setRole(activeRole);
    const rect = button.current!.getBoundingClientRect();
    const width = Math.min(326, window.innerWidth - 24);
    const above = rect.top > 310 || rect.top > window.innerHeight - rect.bottom;
    setPosition({
      width, left: Math.max(12, Math.min(rect.left, window.innerWidth - width - 12)),
      ...(above ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }),
      maxHeight: Math.min(425, (above ? rect.top : window.innerHeight - rect.bottom) - 18),
    });
    void query.refetch();
  }
  useEffect(() => {
    if (!open) return;
    function outside(e: Event) {
      if (!menu.current?.contains(e.target as Node) && !button.current?.contains(e.target as Node)) close();
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
      window.removeEventListener("resize", close);
    };
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const el = menu.current?.querySelector<HTMLElement>('[aria-checked="true"]') ??
      menu.current?.querySelector<HTMLElement>('[role="menuitemradio"]');
    (el || menu.current?.querySelector("button"))?.focus({ preventScroll: true });
  }, [open, role]);
  if (data?.offline) return <span className="text-xs text-ink-muted">离线模式</span>;
  const current = name(activeRole);
  return <>
    <button type="button" ref={button} aria-haspopup="menu" aria-expanded={open} disabled={disabled}
      aria-label={label[activeRole] + " 模型 · " + (current ?? "选择模型")}
      title={label[activeRole] + " · " + (current ?? "选择模型")}
      onClick={toggle} onKeyDown={e => { if (e.key === "ArrowDown") { e.preventDefault(); toggle(); } }}
      className="inline-flex h-8 min-w-0 max-w-44 items-center gap-1 rounded-lg px-2 text-xs font-medium text-ink-secondary hover:bg-hover hover:text-ink disabled:opacity-50">
      <span className="truncate">{current ?? (query.isPending ? "模型…" : "选择模型")}</span>
      <ChevronDown className="size-3.5 shrink-0" />
    </button>
    {error && <span role="alert" className="absolute bottom-full left-0 z-20 rounded-lg bg-elevated px-3 py-2 text-xs text-amber-200">{error}</span>}
    {open && createPortal(<div role="menu" ref={menu} aria-label="选择模型" style={position}
      className="fixed z-[90] flex flex-col overflow-hidden rounded-xl border border-border-strong bg-elevated text-xs text-ink shadow-2xl"
      onKeyDown={e => {
        if (e.key === "Escape") { e.preventDefault(); close(); button.current?.focus(); }
        if (e.key === "ArrowUp" || e.key === "ArrowDown") {
          e.preventDefault();
          const options = [...e.currentTarget.querySelectorAll<HTMLElement>("button:not(:disabled), a")];
          const i = options.indexOf(document.activeElement as HTMLElement);
          options[(i + (e.key === "ArrowUp" ? -1 : 1) + options.length) % options.length]?.focus();
        }
      }}>
      <div className="px-3.5 pt-3 pb-2 font-medium text-ink-secondary">{label[role]}</div>
      {query.isError ? <p className="px-3 py-2 text-amber-200">模型读取失败，请重新打开。</p>
        : !data?.models.length ? <p className="px-3 py-2 text-ink-secondary">{query.isFetching ? "读取中…" : "请先在设置中添加模型"}</p> :
        <>
          {data.models[0].targets[role].scope && <p className="px-3.5 pb-2 leading-5 text-ink-secondary">
            选用即允许向对应服务发送{role === "research" ? "对话、附件片段及研究资料" : "方案、代码片段及检查结果"}。
          </p>}
          <div className="min-h-12 overflow-y-auto px-1.5 pb-1.5">
            {data.models.map(m => <button key={m.id} type="button" role="menuitemradio"
              aria-checked={selected(role) === m.id} title={m.targets[role].destination}
              className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-2 text-left hover:bg-hover focus:bg-hover aria-checked:bg-indigo-500/10"
              onClick={() => {
                if (m.id !== selected(role) || error) choose(role, m.id);
                close();
                if (input.current && !input.current.disabled) input.current.focus({ preventScroll: true });
                else button.current?.focus();
              }}>
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-medium" title={m.name}>{m.name}</span>
                <span className="mt-0.5 block truncate text-[11px] text-ink-secondary" title={m.targets[role].destination}>
                  {m.provider} · {m.targets[role].destination.split("（")[0]}
                </span>
              </span>
              {selected(role) === m.id && <Check className="size-4 shrink-0 text-accent-text" />}
            </button>)}
          </div>
        </>}
      <div className="border-t border-border p-1.5">
        <button type="button" onClick={() => setRole(other)}
          className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-ink-secondary hover:bg-hover">
          {label[other]} <span className="ml-auto truncate">{name(other) ?? "请选择"}</span><ChevronRight className="size-3.5 shrink-0" />
        </button>
        <Link to="/settings/models" target="_blank" rel="noopener noreferrer" className="flex items-center gap-2 rounded-lg px-2 py-2 text-ink-secondary hover:bg-hover">
          <Settings2 className="size-3.5" />模型配置
        </Link>
      </div>
    </div>, document.body)}
  </>;
}
