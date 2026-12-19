import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Cpu, Info, RotateCcw } from "lucide-react";
import { ApiRequestError, fetchOk } from "./api/client";
import type { Schema } from "./api/contracts";
import { sameVersion } from "./api/report";
import { Button, ErrorNotice } from "./components";
import { formatFileSize, formatMemory } from "./display";
import { DiskPolicy, ResourceFields, ResourceSummary, readResources, sameLimits } from "./ResourceFields";

type Limits = Schema["ResourceLimits"];
type Snapshot = Schema["TaskResources"];
type Props = {
  id: string;
  revision: number;
  plan: Schema["PlanDraft"];
  disabled: boolean;
  onEditing: (editing: boolean) => void;
  onApplied: (updated: Snapshot) => void;
};

export function TaskResources({id, revision, plan, disabled, onEditing, onApplied}: Props) {
  const client = useQueryClient();
  const form = useRef<HTMLFormElement>(null);
  const edit = useRef<HTMLButtonElement>(null);
  const [values, setValues] = useState<Limits>();
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(false);
  const [resetKey, reset] = useState(0);
  const url = "/api/tasks/" + encodeURIComponent(id) + "/resources";
  const query = useQuery({
    queryKey: ["resource-limits", id, revision],
    queryFn: async ({signal}): Promise<Snapshot> => (await fetchOk(url, {signal})).json(),
    retry:false, refetchOnWindowFocus:false,
  });
  const snapshot = query.data;
  const env = plan.environment_spec;
  const locked = !!plan.verification_oracle.recheck?.length;
  const stale = snapshot && (snapshot.revision !== revision || !sameVersion(snapshot.reviewed, plan.reference));
  const modified = snapshot && !stale && !sameLimits(snapshot.effective, snapshot.initial);
  const used = snapshot && (snapshot.disk_used_bytes < 2 ** 20
    ? formatFileSize(snapshot.disk_used_bytes) : formatMemory(snapshot.disk_used_bytes));
  const refresh = () => Promise.all(["task", "plan", "research-versions", "resource-limits"].map(
    key => client.invalidateQueries({queryKey:[key,id]})));
  function close() {
    setValues(undefined);
    setDirty(false);
    setError("");
    onEditing(false);
    requestAnimationFrame(() => edit.current?.focus());
  }
  const save = useMutation({
    retry:false,
    mutationFn: async (resources: Limits): Promise<Snapshot> => {
      const body: Schema["ResourceUpdate"] = {command_id:crypto.randomUUID(), expected_revision:revision,
        reviewed:plan.reference, resources};
      return (await fetchOk(url,{method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).json();
    },
    onSuccess: async data => {
      onApplied(data);
      client.setQueryData(["resource-limits",id,data.revision], data);
      await refresh();
      close();
    },
    onError: async e => {
      setError(e.message);
      if (e instanceof ApiRequestError && e.status === 409) await refresh();
    },
  });
  function open() {
    if (!snapshot || stale) return;
    setValues(snapshot.effective);
    onEditing(true);
    requestAnimationFrame(() => form.current?.querySelector("input")?.focus());
  }
  function submit() {
    if (!snapshot || !form.current || disabled || stale || save.isPending) return;
    try {
      const next = readResources(new FormData(form.current));
      if (sameLimits(next, snapshot.effective)) { close(); return; }
      if (next.disk_bytes <= snapshot.disk_used_bytes)
        throw new Error("磁盘额度须高于已占用的 " + used + "。");
      save.mutate(next);
    } catch (e) { setError((e as Error).message); }
  }
  return <section aria-label="任务资源" className="space-y-2.5 border-b border-border pb-3 text-xs">
    <div className="flex flex-wrap items-center justify-between gap-1">
      <h3 className="flex items-center gap-2 text-[13px] font-semibold text-ink">
        <Cpu className="size-4 text-indigo-300" aria-hidden />任务资源
        <span className={"text-xs font-normal " + (dirty || modified ? "text-indigo-300" : "text-ink-secondary")}>
          {locked ? "已冻结" : dirty ? "未应用" : modified ? "本任务已调整" : snapshot && !stale && env.disk_bytes != null ? "默认额度" : ""}
        </span>
      </h3>
      {!values && !locked && <button ref={edit} type="button" disabled={disabled || !snapshot || stale}
        className="rounded-md px-2 py-1 font-medium text-indigo-300 hover:bg-indigo-400/10 disabled:opacity-50"
        aria-expanded={false} onClick={open}>调整</button>}
    </div>
    {values && snapshot ? <form ref={form} className="space-y-2" onChange={()=>{setDirty(true);setError("")}}
      onSubmit={e=>{e.preventDefault();submit()}} onKeyDown={e=>{
        if (e.key==="Escape" && !save.isPending) { e.stopPropagation(); close(); }
      }}>
      <fieldset disabled={save.isPending || disabled} className="min-w-0 space-y-2.5">
        <ResourceFields key={resetKey} limits={values} compact />
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button type="button" className="mr-auto inline-flex items-center gap-1 py-1 text-indigo-300 hover:text-indigo-200"
            onClick={()=>{
              setValues({...snapshot.initial});
              setDirty(!sameLimits(snapshot.initial,snapshot.effective)); setError("");
              reset(key=>key+1);
            }}><RotateCcw className="size-3.5" aria-hidden/>恢复初始值</button>
          <Button size="sm" type="button" onClick={close}>取消</Button>
          <Button size="sm" variant="primary" type="submit" disabled={!dirty || stale}>
            {save.isPending ? "应用中…" : "应用到本任务"}</Button>
        </div>
      </fieldset>
      {error && <ErrorNotice message={error}/>}
    </form> : <ResourceSummary limits={env} />}
    {(query.isError || stale) && !locked && !disabled && <ErrorNotice message={stale ? "方案已变化，请重新读取。" : "未能读取任务额度。"}
      retry={()=>void refresh()} />}
    <div className="flex items-start gap-1.5 leading-5 text-ink-secondary">
      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden/>
      <span>{locked ? "仅重新验证沿用原环境。调整额度需重新执行完整方案。" :
        <>{values && snapshot ? "磁盘已用 " + used + "。" : ""}<DiskPolicy /></>}</span>
    </div>
  </section>;
}
