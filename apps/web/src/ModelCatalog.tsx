import { formatUnits, parseUnits } from "./display";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Bot, Cable, ChevronRight, Download, KeyRound, Network, Plus, Server, Terminal, Trash2 } from "lucide-react";
import { models, type CatalogView, type Provider } from "./api/catalog";
import { isMock } from "./api/client";
import { probeFailures, type Role } from "./api/model-settings";
import { Button, ErrorNotice, Panel, Skeleton } from "./components";
import { Dialog } from "./Dialog";

const catalogKey = ["model-catalog"];
const uid = () => crypto.randomUUID();
// One dollar per million tokens is 1,000 microdollars per thousand tokens.
function withRate(model: Provider["models"][number], draft?: string) {
  if (draft === undefined) return model;
  const rate = draft.trim() === "" ? null : parseUnits(draft.trim(), 3);
  if (rate !== null && (!Number.isSafeInteger(rate) || rate > 1_000_000_000)) {
    throw new Error("估算费率应为 0 至 1000000 美元/百万 Token，最多三位小数。");
  }
  return { ...model, host_rate: false, rate };
}

const blank = (upstream = "") => ({ id: uid(), upstream, alias: "", enabled: true, host_rate: false });
const fresh = (): Provider => ({
  id: uid(), name: "", kind: "openai-compatible", endpoint: "", keys: [], models: [], enabled: true,
});
const roles = { research: "Research Agent", execution: "Execution Agent" };
const diagnostics = { connected: isMock ? "模拟连接成功" : "连接成功", ...probeFailures };
const message = (e: unknown) => e instanceof Error ? e.message : "操作失败，请重试。";

export function ModelCatalog() {
  const client = useQueryClient();
  const query = useQuery({ queryKey: catalogKey, queryFn: models.catalog, retry: false, refetchOnWindowFocus: false });
  const [id, setId] = useState<string>();
  const [lastTest, setLastTest] = useState<Record<string, { config: string; result: string }>>({});
  const [notice, setNotice] = useState("");
  const [creating, setCreating] = useState<Provider>();
  const [dirty, setDirty] = useState(false);
  const data = query.data;
  const providers = data?.catalog.providers ?? [];
  const active = creating || providers.find(p => p.id === id) || providers[0];
  function change(next?: string) {
    if (dirty && !window.confirm("放弃未保存的供应商更改？")) return;
    setDirty(false);
    setCreating(next ? undefined : fresh());
    setId(next);
    setNotice("");
  }
  function saved(view: CatalogView, note: string, selected?: string) {
    client.setQueryData(catalogKey, view);
    void client.invalidateQueries({ queryKey: ["model-selection"] });
    setId(selected);
    setCreating(undefined);
    setDirty(false);
    setNotice(note);
  }
  return <div className="space-y-5">
    <header className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <Link className="inline-flex items-center gap-1 text-xs text-ink-secondary hover:text-ink" to="/settings">
          <ArrowLeft className="size-3.5" />资源与模型
        </Link>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight text-ink">模型配置</h1>
        <p className="mt-1 text-[13px] text-ink-secondary">{isMock ? "MSW 演示 · 请勿填写真实凭据"
          : data?.offline ? "离线模式 · 可保存配置，获取列表与连接测试需要以 real 模式启动 API。"
          : "管理本机模型连接，在对话框底部切换当前任务的模型。"}</p>
      </div>
      <Button variant="primary" disabled={!data || !!creating} onClick={() => change()}><Plus className="size-4" />添加供应商</Button>
    </header>
    {data?.credential_issue && <p role="alert" className="text-xs leading-5 text-amber-200">
      {data.credential_issue} Codex CLI 登录和环境变量凭据仍可使用。
    </p>}
    {notice && !dirty && <p role="status" className="text-xs text-emerald-300">{notice}</p>}
    {query.isError ? <ErrorNotice message={message(query.error)} retry={() => void query.refetch()} /> : !data ? <Skeleton /> :
      <>
        <Defaults key={data.catalog.revision} data={data} disabled={dirty || !!creating}
          apply={view => saved(view, "已保存默认模型，仅影响新任务。", active?.id)} />
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(194px,23%)_minmax(0,1fr)]">
          <Panel title="供应商" noPadding icon={<Network className="size-4" />}>
            <div className="space-y-1 p-2">
              {[...providers, ...(creating ? [creating] : [])].map(p => {
                const selected = p.id === active?.id;
                const Icon = p.kind === "codex" ? Terminal : Server;
                const recent = lastTest[p.id];
                const verified = recent && recent.config === JSON.stringify(p) && !(selected && dirty);
                return <button key={p.id} type="button" aria-pressed={selected} disabled={selected} onClick={() => change(p.id)}
                  className="flex w-full items-center gap-3 rounded-lg p-3 text-left text-ink-secondary hover:bg-hover aria-pressed:bg-indigo-500/10 aria-pressed:text-indigo-200">
                  <Icon className="size-4 shrink-0" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-medium" title={p.name}>{p.name || "新供应商"}</span>
                    <span className="mt-1 block text-[11px] text-ink-secondary">
                      {p.kind === "codex" ? "Codex CLI" : "OpenAI 兼容"} · {p.enabled ?
                        (p.models ?? []).filter(m => m.enabled).length + " 个可用模型" : "已停用"}
                    </span>
                    <span className="mt-1 block truncate text-[11px] text-ink-muted" title={verified ? recent.result : undefined}>
                      {verified ? recent.result : recent ? "待复测" : "尚未测试"}
                    </span>
                  </span>
                  {selected && <ChevronRight className="size-4 shrink-0" />}
                </button>;
              })}
              {!active && <p className="p-3 text-xs text-ink-muted">尚未添加供应商</p>}
            </div>
          </Panel>
          {active ? <ProviderEditor key={active.id + data.catalog.revision} initial={{
            ...active, keys: active.keys ?? [], models: active.models ?? [],
          }} data={data} creating={!!creating} saved={saved} dirty={dirty} setDirty={setDirty}
            onTest={result => setLastTest(prev => ({ ...prev, [active.id]: { config: JSON.stringify(active), result } }))}
            cancel={() => { setCreating(undefined); setDirty(false); }} /> :
            <Panel title="添加第一个连接" icon={<Cable className="size-4" />}>
              <p className="mb-4 text-sm text-ink-secondary">可接入 OpenAI 兼容服务、CLIProxyAPI 网关，或使用宿主机的 Codex CLI 登录。</p>
              <Button onClick={() => change()}><Plus className="size-4" />新建连接</Button>
            </Panel>}
        </div>
      </>}
  </div>;
}

function Defaults({ data, apply, disabled }: { data: CatalogView; apply: (view: CatalogView) => void; disabled: boolean }) {
  const { defaults, providers, revision } = data.catalog;
  const [draft, setDraft] = useState({ research: defaults?.research ?? "", execution: defaults?.execution ?? "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const available = (providers ?? []).filter(p => p.enabled).flatMap(p =>
    (p.models ?? []).filter(m => m.enabled).map(m => ({ id: m.id, label: p.name + " · " +
      (m.alias ? m.alias + " (" + m.upstream + ")" : m.upstream || "宿主默认") })));
  async function save() {
    setBusy(true);
    try { apply(await models.defaults({ ...draft, expected_revision: revision })); }
    catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }
  const valid = (value: string) => available.some(m => m.id === value);
  return <Panel title="新任务默认模型" subtitle="已有对话保留各自选择" icon={<Bot className="size-4" />} accentBar>
    <div className="grid items-end gap-4 md:grid-cols-[1fr_1fr_auto]">
      {(["research", "execution"] as const).map(role => <label key={role} className="min-w-0 text-xs text-ink-secondary">
        {roles[role]}
        <select className="settings-input" disabled={disabled || busy} value={valid(draft[role]) ? draft[role] : ""}
          onChange={e => setDraft({ ...draft, [role]: e.target.value })}>
          <option value="" disabled>{draft[role] ? "原选择不可用，请重选" : "选择模型"}</option>
          {available.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
        </select>
      </label>)}
      <Button onClick={save} disabled={disabled || busy || !valid(draft.research) || !valid(draft.execution) ||
        (draft.research === defaults?.research && draft.execution === defaults.execution)}>保存默认值</Button>
    </div>
    {error && <ErrorNotice message={error} />}
  </Panel>;
}

function ProviderEditor({ initial, creating, saved, data, dirty, setDirty, cancel, onTest }: {
  onTest: (result: string) => void;
  initial: Provider; creating: boolean; data: CatalogView; dirty: boolean; setDirty: (dirty: boolean) => void;
  saved: (view: CatalogView, note: string, id?: string) => void; cancel: () => void;
}) {
  const [p, set] = useState(initial);
  const [rates, setRates] = useState(new Map<string, string>());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState<string>();
  const [tests, setTests] = useState<Record<string, string>>({});
  const [candidates, setCandidates] = useState<string[]>();
  const [checked, setChecked] = useState<string[]>([]);
  const [deleting, setDeleting] = useState(false);
  const [role, setRole] = useState<Role>("research");
  const secrets = useRef(new Map<string, HTMLInputElement>());
  const cli = p.kind === "codex";
  const revision = data.catalog.revision;
  const changedEndpoint = initial.endpoint !== p.endpoint.trim().replace(/\/+$/, "") || initial.kind !== p.kind;
  const active = data.references[p.id] ?? [];
  const defaults = Object.entries(data.catalog.defaults ?? {}).filter(([, id]) => initial.models.some(m => m.id === id));
  const references = [
    ...defaults.map(([r]) => roles[r as Role]),
    ...(active.length ? [active.length + " 个活动任务"] : []),
  ].join("、");
  const savedKey = (id: string) => initial.keys.some(k => k.id === id) && !changedEndpoint;
  function edit(change: Partial<Provider>) {
    setDirty(true);
    set({ ...p, ...change });
    setTests({});
    setError("");
  }
  function updateModel(id: string, change: Partial<Provider["models"][number]>) {
    edit({ models: p.models.map(m => m.id === id ? { ...m, ...change } : m) });
  }
  async function commit(remove = false) {
    setDeleting(false);
    setBusy(true);
    setError("");
    try {
      if (remove) {
        saved(await models.remove(p.id, revision), "供应商已删除。");
        return;
      }
      const provider = { ...p, models: p.models.map(m => withRate(m, rates.get(m.id))) };
      const replacements: Record<string, string> = {};
      for (const k of p.keys) {
        const secret = secrets.current.get(k.id)?.value;
        if (secret) replacements[k.id] = secret;
        else if (!savedKey(k.id) && !isMock) throw new Error("请填写新密钥，或移除该凭据。");
      }
      const view = await models.save({ expected_revision: revision, provider, replacements });
      saved(view, "供应商已保存。", p.id);
    } catch (e) { setError(message(e)); }
    finally {
      secrets.current.forEach(input => { input.value = ""; });
      setBusy(false);
    }
  }
  async function probe(id?: string) {
    setBusy(true);
    setError("");
    try {
      const response = await models.probe(p.id, id ? "test" : "discover",
        { expected_revision: revision, model_id: id, role });
      if (id) {
        const model = p.models.find(m => m.id === id)!;
        const status = diagnostics[response.result];
        setTests(prev => ({ ...prev, [id]: status }));
        onTest(status + " · " + (model.alias || model.upstream || "宿主默认") + (cli ? " · " + roles[role] : ""));
      } else if (response.result !== "connected") setError(diagnostics[response.result] +
        (response.result === "endpoint_not_found" ? "也可手动添加模型。" : ""));
      else {
        setCandidates((response.models ?? []).filter(v => !p.models.some(m => m.upstream === v)));
        setChecked([]);
      }
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }
  const probeDisabled = data.offline || dirty || creating || !p.enabled || busy;
  return <Panel title={creating ? "新供应商" : initial.name} icon={<Cable className="size-4" />} accentBar
    headerRight={<label className="flex items-center gap-2 text-xs text-ink-secondary">
      <input type="checkbox" checked={p.enabled} disabled={busy} onChange={e => edit({ enabled: e.target.checked })} />启用
    </label>}>
    <fieldset disabled={busy} className="min-w-0 space-y-5 text-xs text-ink-secondary">
      <div className="grid gap-3 sm:grid-cols-2">
        <label>供应商名称<input className="settings-input" placeholder="如团队网关" value={p.name} maxLength={128}
          onChange={e => edit({ name: e.target.value })} /></label>
        <label>连接方式<select className="settings-input" value={p.kind} disabled={!creating}
          onChange={e => {
            const kind = e.target.value as Provider["kind"];
            edit({ kind, endpoint: "", keys: [], default_key: null, models: kind === "codex" ? [blank()] : [] });
          }}>
          <option value="openai-compatible">OpenAI 兼容 · Chat Completions</option>
          <option value="codex">Codex CLI</option>
        </select></label>
      </div>
      {cli ? <div className="flex flex-wrap items-center justify-between gap-3">
        <p>使用宿主机登录，测试连接可检查登录状态。模型 ID 留空时沿用 CLI 默认模型。</p>
        <label>测试角色<select className="settings-input" value={role} onChange={e => { setRole(e.target.value as Role); setTests({}); }}>
          <option value="research">Research Agent</option><option value="execution">Execution Agent</option>
        </select></label>
      </div> : <>
        <label className="block">Base URL<input className="settings-input font-mono" type="url" value={p.endpoint}
          placeholder="https://api.example.com/v1" onChange={e => edit({ endpoint: e.target.value })} /></label>
        <div className="space-y-3 border-t border-border pt-4">
          <div className="flex items-center justify-between gap-3">
            <h3 className="flex items-center gap-2 font-medium text-ink"><KeyRound className="size-4" />API Key</h3>
            <Button size="sm" disabled={!!data.credential_issue} onClick={() => {
              const id = uid();
              edit({ keys: [...p.keys, { id, name: "密钥 " + (p.keys.length + 1), source: "vault", version: 1 }],
                default_key: p.keys.length ? p.default_key : id });
            }}><Plus className="size-3.5" />添加密钥</Button>
          </div>
          {data.credential_store && <p>密钥保存位置 · {data.credential_store}</p>}
          {changedEndpoint && initial.keys.length > 0 && <p className="text-amber-200">地址已变化，请重新输入或移除原密钥。</p>}
          {p.keys.map((k, i) => <div key={k.id} className="grid items-end gap-2 sm:grid-cols-[1fr_1.6fr_auto]">
            <label>密钥名称<input className="settings-input" value={k.name} onChange={e =>
              edit({ keys: p.keys.map(key => key.id === k.id ? { ...key, name: e.target.value } : key) })} /></label>
            <label>{savedKey(k.id) ? (k.source === "environment" ? "环境变量" : "宿主凭据库") + " · 留空保留" : "新密钥"}
              <input ref={node => { if (node) secrets.current.set(k.id, node); else secrets.current.delete(k.id); }}
                type="password" autoComplete="new-password" className="settings-input" disabled={isMock || !!data.credential_issue}
                aria-label={"API Key " + (i + 1)} onChange={() => edit({})}
                placeholder={isMock ? "演示模式" : savedKey(k.id) ? "••••••••" : "仅写入宿主凭据库"} />
            </label>
            <Button variant="ghost" aria-label={"移除密钥 " + k.name} onClick={() => {
              if (p.default_key === k.id || p.models.some(m => m.key_id === k.id)) {
                setError("请先修改使用该密钥的供应商默认凭据和模型凭据，再移除密钥。");
                return;
              }
              edit({ keys: p.keys.filter(key => key.id !== k.id) });
            }}><Trash2 className="size-4" /></Button>
          </div>)}
          <label className="block">默认凭据<select className="settings-input" value={p.default_key ?? ""}
            onChange={e => edit({ default_key: e.target.value || null })}>
            <option value="">无鉴权</option>{p.keys.map(k => <option key={k.id} value={k.id}>{k.name}</option>)}
          </select></label>
        </div>
      </>}
      <div className="space-y-3 border-t border-border pt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-medium text-ink">模型 · {p.models.length}</h3>
          <div className="flex gap-2">
            {!cli && <Button size="sm" disabled={probeDisabled} onClick={() => void probe()}><Download className="size-3.5" />获取列表</Button>}
            <Button size="sm" onClick={() => {
              const model = blank();
              edit({ models: [model, ...p.models] });
              setExpanded(model.id);
            }}><Plus className="size-3.5" />手动添加</Button>
          </div>
        </div>
        {!data.offline && (dirty || creating || !p.enabled) && <p>保存并启用供应商后，可测试连接{!cli && "或获取模型列表"}。</p>}
        {!isMock && !data.offline && !dirty && !creating && p.enabled && p.models.length > 0 &&
          <p>测试连接会发送一次 ping，可能产生费用。</p>}
        <div className="max-h-[460px] divide-y divide-border overflow-auto">
          {p.models.map((m, i) => <div key={m.id} className="py-2">
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" aria-expanded={expanded === m.id} onClick={() => setExpanded(expanded === m.id ? undefined : m.id)}
                className="flex min-w-24 flex-1 items-center gap-2 truncate rounded-md py-1 text-left font-medium text-ink hover:text-accent-text">
                <ChevronRight className={"size-3.5 shrink-0 text-ink-muted " + (expanded === m.id ? "rotate-90" : "")} />
                <span className="truncate" title={m.upstream}>{m.alias || m.upstream || (cli ? "宿主默认" : "新模型")}</span>
              </button>
              <label className="flex items-center gap-2"><input type="checkbox" checked={m.enabled}
                onChange={e => updateModel(m.id, { enabled: e.target.checked })} />启用</label>
              {tests[m.id] && <span role="status">{tests[m.id]}</span>}
              <Button size="sm" disabled={probeDisabled || !m.enabled} onClick={() => void probe(m.id)}>测试连接</Button>
              <Button size="sm" variant="ghost" aria-label={"移除模型 " + (i + 1)} onClick={() => edit({
                models: p.models.filter(item => item.id !== m.id),
              })}><Trash2 className="size-3.5" /></Button>
            </div>
            {expanded === m.id && <div className="mt-2 grid gap-3 rounded-lg bg-elevated p-3 sm:grid-cols-2">
              <label>模型 ID<input className="settings-input font-mono" value={m.upstream} placeholder={cli ? "宿主默认" : "上游模型 ID"}
                onChange={e => updateModel(m.id, { upstream: e.target.value })} /></label>
              <label>显示别名<input className="settings-input" value={m.alias} placeholder="选填" onChange={e => updateModel(m.id, { alias: e.target.value })} /></label>
              {!cli && <label>模型凭据<select className="settings-input" value={m.key_id ?? ""}
                onChange={e => updateModel(m.id, { key_id: e.target.value || null })}>
                <option value="">使用供应商默认凭据</option>{p.keys.map(k => <option value={k.id} key={k.id}>{k.name}</option>)}
              </select></label>}
              <label>估算费率 · 美元 / 百万 Token
                <input className="settings-input" inputMode="decimal"
                  value={rates.get(m.id) ?? (m.rate == null ? "" : formatUnits(m.rate, 3))}
                  placeholder={m.host_rate && rates.get(m.id) === undefined ? "沿用宿主费率" : "未知"}
                  onChange={e => {
                    setRates(new Map(rates).set(m.id, e.target.value));
                    setDirty(true);
                    setError("");
                  }} />
              </label>
            </div>}
          </div>)}
        </div>
      </div>
      {error && <ErrorNotice message={error} />}
      {dirty && references && <p>当前引用 · {references}</p>}
      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
        {!creating && <Button className="mr-auto" variant="danger" onClick={() => setDeleting(true)}>删除供应商</Button>}
        {(dirty || creating) && <Button variant="ghost" onClick={() => {
          set(initial);
          setRates(new Map());
          secrets.current.forEach(node => { node.value = ""; });
          setError("");
          cancel();
        }}>取消</Button>}
        <Button variant="primary" disabled={!dirty || !p.name.trim() || (!cli && (!p.endpoint.trim() || p.models.some(m => !m.upstream.trim())))}
          onClick={() => void commit()}>{busy ? "处理中…" : "保存供应商"}</Button>
      </div>
    </fieldset>
    {deleting && <Dialog title="删除供应商" onDismiss={() => setDeleting(false)}>
      <p>将删除 {initial.name} 及其模型和保存的密钥。</p>
      {references && <p>请先解除以下引用。{references}</p>}
      {active.length > 0 && <p className="max-h-28 overflow-auto font-mono text-xs break-all">{active.join(" · ")}</p>}
      <div className="flex justify-end gap-2">
        <Button onClick={() => setDeleting(false)}>取消</Button>
        <Button variant="danger" onClick={() => void commit(true)}>确认删除</Button>
      </div>
    </Dialog>}
    {candidates && <Dialog title="导入模型" onDismiss={() => setCandidates(undefined)}>
      {!candidates.length && <p>没有可添加的模型。可返回手动添加。</p>}
      <div className="max-h-72 space-y-2 overflow-auto">{candidates.map(value =>
        <label key={value} className="flex items-center gap-2 break-all">
          <input type="checkbox" checked={checked.includes(value)} onChange={e =>
            setChecked(e.target.checked ? [...checked, value] : checked.filter(v => v !== value))} />{value}
        </label>)}</div>
      <Button variant="primary" disabled={!checked.length} onClick={() => {
        edit({ models: [...p.models, ...checked.map(blank)] });
        setCandidates(undefined);
      }}>添加所选模型（{checked.length}）</Button>
    </Dialog>}
  </Panel>;
}
