import { requestId } from "./lan";
import { TaskResources } from "./TaskResources";
import { ExperimentDetails } from "./ExperimentDetails";
import { localKey } from "./api/session";
import { formatFileSize, researchModeLabels } from "./display";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, BookOpen, FileText, MessageSquare, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, artifactUrl, ApiRequestError } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { taskPath } from "./api/task-navigation";
import { ChatComposer } from "./ChatComposer";
import { appendFiles, draftKey, prepareUploads, useDraft, type Draft, type Upload } from "./composerDraft";
import { Button, ErrorNotice } from "./components";
import { MarkdownMessage } from "./MarkdownMessage";
import { ReasoningPreview } from "./ReasoningPreview";
import { useTaskEvents } from "./TaskEventProvider";
import { comparisonPlan, PlanChanges } from "./PlanChanges";
import { Transcript } from "./Transcript";
import { FrozenInputs, InputActivity } from "./PublicInputs";

type Task = Schema["TaskDetail"];
type Plan = Schema["PlanDraft"];
type Candidate = Schema["CandidateSolution"];
type Goal = Schema["GoalCardVersion"];
type Action = Schema["ResearchMessage"]["action"];
const uid = () => requestId().replaceAll("-", "");
const card = "space-y-3 rounded-xl border border-indigo-300/20 bg-indigo-400/5 p-4";
const muted = "text-xs leading-5 text-ink-secondary";

function GoalChange({before, goal, pending, approve}: {
  before: Goal; goal: Goal; pending: boolean; approve: () => void;
}) {
  const fields = (g: Goal) => ({
    目标:g.goal.value, 实际:g.observed_behavior.value, 预期:g.expected_behavior.value,
    环境:g.environment.map(f => f.name + " " + f.value).join("、"),
    约束:g.constraints.map(f => f.value).join("；"),
    验收:g.acceptance_criteria.map(f => f.value).join("；"),
    复现:g.reproduction_steps.map(f => f.value).join("；"),
    方法:g.specified_solution || researchModeLabels[g.research_mode],
  });
  const old = fields(before);
  return <section className={card}>
    <h3 className="font-semibold">核对目标变更 · v{before.version} → v{goal.version}</h3>
    {Object.entries(fields(goal)).map(([name, value]) => {
      const prior = old[name as keyof typeof old];
      if (!prior && !value) return null;
      return <div key={name} className="break-words text-sm">
        <span className={muted}>{name}　</span>
        {value !== prior && prior && <del className="mr-2 text-ink-muted">{prior}</del>}
        <span className={value !== prior ? "text-amber-200" : ""}>{value || "移除"}</span>
      </div>;
    })}
    <div className="flex flex-wrap items-center gap-4">
      <Button disabled={pending} onClick={approve}>确认变更并继续研究</Button>
      <Link className="text-xs text-indigo-200" to={`/tasks/${goal.task_id}/chat`}>编辑目标</Link>
    </div>
  </section>;
}

function executionSignature(item: Candidate, plan: Plan, includeLimits = true) {
  const env = plan.environment_spec;
  const environment = includeLimits ? env : { ...env, cpu_millicores: undefined, memory_bytes: undefined, disk_bytes: undefined };
  const lines = [item.steps, item.prerequisites,plan.reproduction_steps].map(group => group.map(s => s.trim()));
  const oracle = plan.verification_oracle;
  return JSON.stringify([lines, item.target, oracle.rules, plan.goal_version, environment, plan.execution_scope,
    oracle.failure_assertions, oracle.acceptance_assertions, oracle.regression_assertions,
    oracle.files.map(file => [file.path, file.artifact.sha256]), oracle.public_inputs]);
}

function PlanList({id, revision, plan, previous, current, choose, canRun, confirm, pending}: {
  id: string; revision: number; plan: Plan; previous?: Plan; current: Candidate; choose: (c: Candidate) => void;
  canRun: boolean; confirm: (ids: string[]) => void; pending: boolean;
}) {
  const key = localKey("repro:selection:" + id);
  const [marks, mark] = useState<Record<string, string>>(() => {
    try { return JSON.parse(localStorage.getItem(key) || "{}") || {}; } catch { return {}; }
  });
  const [review, setReview] = useState("");
  const [editing, setEditing] = useState("");
  const [preserve, setPreserve] = useState<{hash:string;ids:string[]}>();
  if (preserve?.hash === plan.reference.content_hash) {
    mark(Object.fromEntries(plan.candidates.filter(c=>preserve.ids.includes(c.candidate_id))
      .map(c=>[c.candidate_id,executionSignature(c,plan)])));
    setPreserve(undefined);
  }
  const adjusting = editing === plan.reference.content_hash;
  const checked = plan.candidates.filter(c => marks[c.candidate_id] === executionSignature(c,plan));
  const version = plan.reference;
  const prior = (c: Candidate) => previous?.candidates.find(p => p.candidate_id === c.candidate_id);
  const changed = (c: Candidate) => !!prior(c) && executionSignature(prior(c)!, previous!, false) !== executionSignature(c, plan, false);
  useEffect(() => {
    const valid = Object.fromEntries(checked.map(c => [c.candidate_id, executionSignature(c,plan)]));
    if (Object.keys(valid).length !== Object.keys(marks).length) mark(valid);
    try { localStorage.setItem(key, JSON.stringify(valid)); } catch { /* In-memory selection still works. */ }
  }, [marks, plan]);
  const old = prior(current);
  return <div className="flex min-h-0 flex-1 flex-col">
    <div className="max-h-[35%] shrink-0 space-y-1 overflow-auto border-b border-border p-3">
      <p className={muted}>方案 v{version.version} · {canRun ? "勾选要执行的方案" : "仅供查阅"}</p>
      {plan.candidates.map((c, i) => <div key={c.candidate_id} className={"flex items-center gap-2 rounded-lg px-3 py-2 " +
          (current === c ? "bg-indigo-400/15 text-indigo-100" : "hover:bg-white/5")}>
        <input type="checkbox" className="size-4 shrink-0 accent-indigo-400" aria-label={"执行 " + c.title}
          disabled={!canRun || pending} checked={checked.includes(c)}
          onChange={e => {
            const next = {...marks};
            if (e.target.checked) next[c.candidate_id] = executionSignature(c,plan);
            else delete next[c.candidate_id];
            mark(next); setReview("");
          }} />
        <button className="flex min-w-0 flex-1 items-center gap-2 text-left text-sm" aria-pressed={c === current}
          onClick={() => choose(c)}><span className="text-xs text-ink-muted">{i+1}</span>
          <span className="truncate" title={c.title}>{c.title}</span>
          {changed(c) && <span className="ml-auto shrink-0 text-xs text-amber-200">有变更</span>}
          {previous && !prior(c) && <span className="ml-auto text-xs text-emerald-300">新增</span>}
        </button>
      </div>)}
    </div>
    <div key={current.candidate_id} className="min-h-0 flex-1 space-y-4 overflow-auto break-words p-5 text-sm leading-6">
      <h3 className="font-semibold">{current.title}</h3>
      {!!plan.verification_oracle.recheck?.length &&
        <p className="text-amber-200">仅重新验证 · 复用已冻结的补丁和环境，不再调用修复 Agent。</p>}
      {current.target && <section className="space-y-1 break-words rounded-lg border border-border p-3 text-xs">
        <h4 className="font-medium text-indigo-200">计划变更范围</h4>
        <p>文件 · {current.target.files.join("、") || "保持原样"}</p>
        <p>直接依赖 · {[...current.target.dependencies, ...current.target.remove_dependencies.map(d => "移除 " + d)].join("、") || "保持原样"}</p>
        {current.target.variables.map(([key, value]) => <p key={key}>{key} = {value}</p>)}
      </section>}
      <PlanChanges id={id} before={previous} plan={plan}/>
      {current.derivation && <MarkdownMessage text={current.derivation}/>}
      {(["prerequisites","steps"] as const).map(field => <section key={field}>
        <h4 className="mb-2 text-xs font-medium text-indigo-200">{field === "steps" ? "执行步骤" : "前置条件"}</h4>
        {old && old[field].map((s,i) => s !== current[field][i] &&
          <del key={i} className="block text-rose-200/70">{s}</del>)}
        {current[field].length ? <ol className="list-decimal space-y-2 pl-5">
          {current[field].map((s,i) => <li key={i} className={old && old[field][i] !== s ? "text-amber-200" : ""}>{s}</li>)}
        </ol> : <p className={muted}>无额外要求</p>}
      </section>)}
      {plan.source_evidence.filter(e => current.evidence_ids.includes(e.evidence_id)).map(e =>
        <details key={e.evidence_id}><summary className="cursor-pointer break-all text-xs text-indigo-200">{e.source_url}</summary>
          <p className={muted}>{e.excerpt}</p></details>)}
    </div>
    <footer className="flex max-h-[62%] shrink-0 flex-col gap-2 overflow-y-auto border-t border-border bg-surface px-4 py-3">
      <TaskResources key={version.content_hash} id={id} plan={plan} revision={revision}
        disabled={pending || !canRun} onEditing={value=>{setEditing(value ? version.content_hash : "");setReview("")}}
        onApplied={updated=>{
          if (updated.reviewed) setPreserve({hash:updated.reviewed.content_hash, ids:checked.map(c=>c.candidate_id)});
        }} />
      {review === version.content_hash && canRun ?
        <><div className="min-h-12 space-y-1.5 overflow-y-auto text-xs leading-5 [overflow-wrap:anywhere]">
            <p className="text-sm font-medium">确认执行 v{version.version} 的 {checked.map(c => c.title).join("、")}？</p>
            <p>允许写入 · {plan.execution_scope.writable_paths.join("、") || "无"}</p>
            {!plan.execution_scope.experiment && <>
              <p>基础镜像 · {plan.environment_spec.base_image}</p>
              <p>依赖 · {plan.environment_spec.dependencies.join("、") || "无需额外安装"}</p>
            </>}
            {plan.execution_scope.experiment ? <ExperimentDetails plan={plan} /> : plan.execution_scope.setup_network_hosts.length ?
              <p className="text-amber-200">确认后允许准备阶段访问 {plan.execution_scope.setup_network_hosts.join("、")}
                {plan.execution_scope.setup_network_hosts.some(host => host === "pypi.org" || host === "pypi.tuna.tsinghua.edu.cn") && " 下载依赖及其传递依赖的 wheel"}。实验阶段断网。</p>
              : <p>准备与实验阶段均断网。</p>}
            <FrozenInputs oracle={plan.verification_oracle}/>
          </div>
          <div className="flex shrink-0 items-center gap-3">
            <Button size="sm" variant="primary" disabled={pending} onClick={() => confirm(checked.map(c => c.candidate_id))}>确认并开始执行</Button>
            <Button size="sm" variant="ghost" onClick={() => setReview("")}>返回审阅</Button>
          </div></> :
        <Button className="w-full" variant="primary" disabled={adjusting || !checked.length || !canRun || pending} onClick={() => setReview(version.content_hash)}>
          审阅并执行 · 已选 {checked.length} 项</Button>}
    </footer>
  </div>;
}

export function ResearchChat({task, details}: {task:Task; details:()=>void}) {
  const {id, revision, waiting_reason: reason} = task;
  const client = useQueryClient();
  const navigate = useNavigate();
  const {events, live} = useTaskEvents();
  const [mobile, showPlans] = useState(false);
  const [view, setView] = useState("");
  const [reference, cite] = useState<Draft["reference"]>();
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Upload[]>([]);
  const [url, setUrl] = useState("");
  const [showUrl, toggleUrl] = useState(false);
  const [error, warn] = useState("");
  const controller = useRef<AbortController | null>(null);
  const running = task.status === "RESEARCHING";
  const versions = useQuery({queryKey:["research-versions",id,revision], queryFn:()=>api.researchVersions(id),
    placeholderData:keepPreviousData,refetchInterval:running ? 2500 : false});
  const messages = useQuery({queryKey:["messages",id], queryFn:()=>api.messages(id)});
  const goal = useQuery({queryKey:["goal",id, revision], queryFn:()=>api.goal(id), enabled:reason==="confirm_goal"});
  const outcome = useQuery({queryKey:["research-outcome",id,revision], queryFn:()=>api.researchOutcome(id),
    enabled:!running && !!task.research_status});
  const data = versions.data;
  const plan = data?.drafts[0]?.draft;
  useEffect(() => {
    if (data && data.revision > revision) void client.invalidateQueries({queryKey:["task",id]});
  }, [data,revision,client,id]);
  const ready = data?.revision === revision && !versions.isFetching && !versions.isError;
  const current = plan?.candidates.find(c=>c.candidate_id===view) || plan?.candidates[0];
  const makeRef = (c:Candidate) => ({id:c.candidate_id, title:c.title, version:plan!.reference.version,
    hash:plan!.reference.content_hash});
  const linked = useMemo(() => reference === undefined && current && plan?.goal_version.content_hash === task.goal_version?.content_hash
    ? makeRef(current) : reference, [reference, current, plan, task.goal_version]);
  const stale = linked && (linked.hash !== plan?.reference.content_hash || plan?.goal_version.content_hash !== task.goal_version?.content_hash);
  const analyzing = running && data?.revision === revision && data.analyzing_execution;
  const canSend = running || reason==="confirm_package" || reason==="research_followup" ||
    (data?.revision === revision && data.can_continue);
  const afterRun = !!outcome.data?.source_execution && outcome.data.source_execution.run_id === task.latest_run_id;
  const job = data?.active_job_id;
  const frame = running && job === live?.job_id ? live : undefined;
  const steps = events.flatMap(e => e.type === "research.progress" && e.payload.job_id === job ? [e.payload.summary] : []);
  async function refresh() {
    await Promise.all(["task","messages","tasks","dashboard","progress","plan","research-versions","research-outcome","goal"]
      .map(k=>client.invalidateQueries({queryKey:k==="tasks" || k==="dashboard" ? [k] : [k,id]})));
  }
  const mutate = useMutation({mutationFn: async (operation:()=>Promise<void>)=>operation(),
    onError: async err => { warn(err.message); if (err instanceof ApiRequestError && err.status===409) await refresh(); },
    onSettled:()=>{ controller.current=null; }});
  const busy = mutate.isPending;
  const storage = useDraft(draftKey(id,"research"),{text,files,url,reference:linked}, saved=>{
    setText(saved.text); setFiles(saved.files); setUrl(saved.url??""); toggleUrl(!!saved.url);
    cite(saved.reference); setView(saved.reference?.id || "");
  },busy);
  function choose(c:Candidate) { setView(c.candidate_id); cite(undefined); }
  function pinDraft() {
    if (!text && !url && !files.length && reference === undefined && linked) cite(linked);
  }
  function add(list:FileList|null) {
    pinDraft();
    try { setFiles(appendFiles(files,list)); warn(""); } catch (e) { warn((e as Error).message); }
  }
  function send(action: Action = "auto", option?:string, only?:number) {
    if (controller.current || busy || !canSend || !ready) return;
    if (stale && only===undefined) return warn("引用已过期，请移除引用或重新查看方案。");
    const content = option || text.trim() || url.trim() || files.map(f=>f.file.name).join("、");
    if (!content) return;
    warn("");
    controller.current = new AbortController();
    const input = {id: uid(), signal:controller.current.signal};
    mutate.mutate(async()=>{
      if (only !== undefined) {
        await prepareUploads(id,[files[only]],([item])=>setFiles(old=>old.map((u,i)=>i===only?item:u)),input);
        return;
      }
      const ids = option ? [] : await prepareUploads(id,files,setFiles,input);
      const body: Schema["ResearchMessage"] = {text:content, action, expected_revision:revision, goal_version:task.goal_version!,
        attachment_ids:ids, url:option?undefined:url.trim()||undefined, command_id:input.id,
        citation:linked && plan ? {version:plan.reference, candidate_id:linked.id}:null};
      await api.researchMessage(id,body,input).catch(err=>{
        if (err instanceof ApiRequestError || input.signal.aborted) throw err;
        return api.researchMessage(id,body,input);
      });
      if (!option) {
        setText(old=>old===text?"":old); setFiles([]); setUrl(""); toggleUrl(false); cite(reference === null ? null : undefined);
      }
      await refresh();
    });
  }
  function recover(previous = false) {
    const failed = data?.failed_job_id;
    if (!failed || !ready || busy) return;
    const body = {command_id:uid(), goal_version:task.goal_version!, expected_revision:revision};
    warn("");
    mutate.mutate(async()=>{
      if (previous && plan) await api.revalidate(id,{...body,failed_job_id:failed,draft_version:plan.reference});
      else await api.retryResearch(id,failed,body);
      await refresh();
    });
  }
  function approve(ids?:string[]) {
    if (!ready || busy) return;
    warn("");
    mutate.mutate(async()=>{
      const result = ids ? await api.confirmPlan(id,{reviewed:plan!.reference, expected_revision:revision, selected_candidate_ids:ids})
        : await api.confirmGoal(id,{reviewed:goalReference(goal.data!),expected_revision:revision});
      await refresh();
      if (ids) navigate(taskPath(result.task));
    });
  }
  const queryError = versions.error || goal.error || messages.error || outcome.error;
  return <div className="flex min-h-0 flex-1 overflow-hidden">
    <section className={(mobile?"hidden ":"flex ")+"min-w-0 flex-1 flex-col md:flex"}>
      <header className="flex items-center gap-3 border-b border-border px-5 py-3">
        <MessageSquare className="size-4 text-indigo-300"/><h2 className="text-sm font-medium">研究对话</h2>
        <button className="ml-auto flex items-center gap-1 text-xs text-ink-secondary" onClick={details}>
          <BookOpen size={14}/>研究详情与历史</button>
        <button className="text-xs text-indigo-200 md:hidden" onClick={()=>showPlans(true)}>方案 {plan?.candidates.length??0}</button>
      </header>
      <InputActivity id={id} requests={data?.input_requests}/>
      <Transcript>
        <div className="mx-auto max-w-3xl space-y-6 p-5">
          {messages.data?.map(m=><article key={m.message_id} className={m.role==="user"?
            "ml-auto w-fit max-w-[92%] rounded-2xl rounded-br-md bg-indigo-400/15 px-4 py-3 text-sm":"min-w-0"}>
            {m.role==="user"?<p className="whitespace-pre-wrap break-words">{m.text}</p>:<MarkdownMessage text={m.text}/>}
            {m.attachments.map((f, index)=><a key={f.artifact_id} href={artifactUrl(id,f.artifact_id)} download={f.filename||true}
              className="mt-2 flex items-center gap-2 text-xs text-indigo-200"><FileText size={14}/>{f.filename || "附件 " + (index + 1)} · {formatFileSize(f.size_bytes)}</a>)}
            {m.generation_status && <span className={muted}>{m.generation_status==="failed"?"回复失败":"已停止"}</span>}
          </article>)}
          {analyzing && <p className={muted}>我正在核对本次执行的日志和验收结果。你可以先写下想补充的信息。</p>}
          {running && <div className="space-y-3" role="status">
            {frame?.reasoning && <p className={muted}>{steps.at(-1)?.includes("秒后重试") ? steps.at(-1) : frame.stage}</p>}
            <ReasoningPreview text={frame?.reasoning} steps={["正在研究",...steps,...(frame?.stage?[frame.stage]:[])]}/>
            {frame?.text && <MarkdownMessage streaming text={frame.text}/>}
          </div>}
          {ready && reason==="confirm_goal" && data?.goals[0] && goal.data && <GoalChange before={data.goals[0]}
            goal={goal.data} pending={busy||goal.isFetching||!!task.clarification_id||goal.data.version<=data.goals[0].version}
            approve={()=>approve()}/>}
          {ready && !running && data.options && <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy} onClick={()=>send("answer",data.options!)}>仅了解现有方案</Button>
            <Button size="sm" disabled={busy} onClick={()=>send("research",data.options!)}>按此方向补研</Button>
            <Button size="sm" disabled={busy} onClick={()=>send("goal",data.options!)}>设为目标约束</Button>
          </div>}
          {!running && reason==="confirm_package" && plan && <p className={muted}>方案 v{plan.reference.version} 已就绪，共 {plan.candidates.length} 项。请核对执行步骤和前置条件。</p>}
          {reason==="research_followup" && !afterRun && outcome.data?.status !== "failed" && <div className={card}>
            {outcome.data?.questions.join(" ") || "暂未找到适用方案，可以补充条件后继续研究。"}</div>}
          {!running && afterRun && ready && data.trigger_notice &&
            <article className={card}><h3 className="mb-1 font-medium">复现步骤检查</h3>{data.trigger_notice}</article>}
          {!running && afterRun && <button className="text-xs text-indigo-200 hover:underline"
            onClick={()=>navigate("/tasks/"+encodeURIComponent(id)+"/execution")}>查看本次执行记录</button>}
          {task.status==="FAILED" && data?.failed_job_id && <div className={card}>
            <h3 className="font-medium">本轮研究未完成</h3>
            <p className={muted}>重试将从可用断点继续。{plan && "原有方案仍可查阅，暂不能执行。"}</p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={busy||!ready} onClick={()=>recover()}>重试研究</Button>
              {plan && data.recoverable && <Button size="sm" disabled={busy||!ready} onClick={()=>recover(true)}>
                重新校验方案 v{plan.reference.version}</Button>}
            </div>
          </div>}
          {!running && !afterRun && (reason==="confirm_package" || reason==="research_followup") && outcome.data?.warnings.map((w,i)=>
            <p key={i} className="text-xs text-amber-200">{w}</p>)}
          {!canSend && reason!=="confirm_goal" && <button className="text-indigo-200" onClick={details}>查看研究状态和可用操作</button>}
        </div>
      </Transcript>
      <div className="mx-auto w-full max-w-3xl space-y-2 px-4 pb-4">
        {queryError && <ErrorNotice message={queryError.message} retry={()=>void refresh()}/>}
        {canSend && linked && <button className={"flex max-w-full items-center gap-2 rounded-md bg-white/5 px-3 py-1.5 text-xs "+
          (stale?"text-amber-200":"text-indigo-200")} onClick={()=>cite(null)} aria-label="移除方案引用">
          <span className="truncate">{stale?"已过期":"引用"} · v{linked.version} · {linked.title}</span><X size={13}/></button>}
        {canSend && <div onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault(); if(!busy)add(e.dataTransfer.files);}}>
          <ChatComposer text={text} onTextChange={s=>{pinDraft(); setText(s);}} onSend={()=>send()} stagedFiles={files}
            onRetryFile={i=>send("auto",undefined,i)} onSelectFile={add} onRemoveFile={i=>setFiles(files.filter((_,n)=>n!==i))}
            url={url} onUrlChange={s=>{pinDraft(); setUrl(s);}} showUrl={showUrl} onToggleUrl={toggleUrl} onImportUrl={()=>send()}
            busy={busy||!ready||!!analyzing} readOnly={false} onCancelSubmission={busy && controller.current ? ()=>controller.current?.abort() : undefined}
            placeholder={analyzing ? "正在分析执行结果，完成后可发送…" : running ? "补充要求，发送后按新方向继续研究…" :
              afterRun || task.status==="FAILED" ? "询问失败原因、补充线索或一起规划下一步…" : "询问方案、补充资料或修改目标…"} />
        </div>}
        {(storage || error) && <ErrorNotice message={error||storage}/>}
      </div>
    </section>
    <aside className={(mobile?"flex ":"hidden ")+"min-h-0 w-full flex-col border-l border-border bg-white/[.015] md:flex md:w-[39%] md:min-w-72 xl:max-w-lg"}>
      <header className="flex items-center gap-3 border-b border-border px-5 py-3">
        <button onClick={()=>showPlans(false)} aria-label="返回对话" className="md:hidden"><ArrowLeft size={16}/></button>
        <h2 className="text-sm font-medium">候选方案</h2>
        <span className={"ml-auto "+muted}>目标 v{task.goal_version?.version}</span>
      </header>
      {plan && current ? <PlanList id={id} revision={revision} plan={plan} previous={comparisonPlan(data)} current={current}
        choose={choose} canRun={!!data?.drafts[0].confirmable && reason==="confirm_package" && ready}
        pending={busy} confirm={approve}/> : <p className="m-auto p-6 text-sm text-ink-secondary">{running?"研究完成后，方案将在这里展示。":"暂无可用方案"}</p>}
    </aside>
  </div>;
}
