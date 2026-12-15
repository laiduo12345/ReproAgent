import { useLayoutEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Cable, KeyRound, LoaderCircle } from "lucide-react";
import { ApiRequestError, isMock } from "./api/client";
import {
  settings, normalizeEndpoint, type ProbeResult, type ModelSettings,
  type ModelUpdate, type Role,
} from "./api/model-settings";
import { Button, ErrorNotice, Panel, Skeleton } from "./components";
import { useOutboundConsent } from "./OutboundConsent";

const results: Record<ProbeResult, string> = {
  connected: isMock ? "模拟连接成功" : "模型连接成功",
  provider_error: "模型服务未返回有效结果，请检查服务和宿主机登录状态。",
  auth_failed: "鉴权失败，请核对凭据。",
  login_expired: "CLI 登录已失效，请在宿主机重新登录后测试。",
  unreachable: "端点不可达或请求超时，请检查地址与网络。",
  model_not_found: "未找到所选模型，请检查模型名称。",
};

export function ModelPanel({ role }: { role: Role }) {
  const research = role === "research";
  const [written, setWritten] = useState<number | null>(null);
  const query = useQuery({
    queryKey: ["model", role], queryFn: ({ signal }) => settings.model(role, signal),
    retry: false, refetchOnWindowFocus: false,
  });
  return (
    <Panel title={research ? "Research Agent" : "Execution Agent"}
      subtitle={research ? "澄清问题、检索资料与推导方案" : "复现故障、执行修复与检查结果"}
      icon={<Bot className="size-4" />} accentBar
      headerRight={query.data && <span className="font-mono text-[11px] text-ink-muted">v{query.data.revision}</span>}>
      {query.isError && !query.data ? <ErrorNotice message="模型设置读取失败。" retry={() => void query.refetch()} />
        : query.data ? <ModelForm key={query.data.revision} role={role} saved={query.data} written={written} onSave={setWritten} />
        : <Skeleton />}
    </Panel>
  );
}

function ModelForm({ role, saved, written, onSave }: {
  role: Role; saved: ModelSettings; written: number | null; onSave: (revision: number) => void;
}) {
  const client = useQueryClient();
  const [provider, setProvider] = useState(saved.provider);
  const [endpoint, setEndpoint] = useState(saved.endpoint);
  const [model, setModel] = useState(saved.model);
  const [clear, setClear] = useState(false);
  const [hasInput, setHasInput] = useState(false);
  const [pending, setPending] = useState<"save" | "test" | null>(null);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);
  const [testedKey, setTestedKey] = useState(false);
  const [conflict, setConflict] = useState(false);
  const key = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const { ask, consentDialog } = useOutboundConsent("连接测试");
  const compatible = provider === "openai-compatible";
  const address = compatible ? normalizeEndpoint(endpoint) : "";
  const same = compatible && saved.provider === provider && address === saved.endpoint;
  const reusable = same && !!saved.masked_key;
  const queryKey = ["model", role];

  useLayoutEffect(() => () => controller.current?.abort(), []);

  function discardKey() {
    if (key.current) key.current.value = "";
    setHasInput(false);
    setClear(false);
    setTestedKey(false);
  }
  function edit() {
    setFeedback(null);
    if (pending === "test") {
      controller.current?.abort();
      setPending(null);
    }
  }
  async function submit(action: "save" | "test") {
    if (pending || conflict) return;
    const fail = (text: string) => setFeedback({ ok: false, text });
    if (compatible && !address) return fail("请填写不含凭据、查询参数和片段的 HTTPS 端点。本机地址可用 HTTP。");
    if (compatible && !model.trim()) return fail("请填写模型名称。");
    const replace = !!key.current?.value.trim();
    if (testedKey && !replace) return fail("上次的临时密钥已清除，请重新输入后提交。");
    if (compatible && hasInput && !replace) return fail("密钥不能只包含空格。");
    if (compatible && !reusable && !replace && !clear) return fail("请为此端点输入新密钥或选择不使用凭据。");

    // Never forward a secret to an MSW endpoint. Only simulate the intended operation.
    const draft: ModelUpdate = {
      expected_revision: saved.revision, provider, model: model.trim(), endpoint: address ?? "",
      ...(!isMock && compatible && replace ? { api_key: key.current!.value.trim() } : {}),
      credential: !compatible || clear ? "clear" : replace ? "replace" : "keep",
    };
    const current = new AbortController();
    controller.current = current;
    setFeedback(null);
    setPending(action);
    setTestedKey(replace);
    if (key.current) key.current.value = "";
    setHasInput(false);
    try {
      if (action === "test") {
        const response = await settings.test(role, draft, ask, current.signal);
        if (!current.signal.aborted) setFeedback({
          ok: response.result === "connected", text: results[response.result],
        });
      } else {
        const updated = await settings.saveModel(role, draft);
        onSave(updated.revision);
        client.setQueryData(queryKey, updated);
        await client.invalidateQueries({ queryKey });
      }
    } catch (error) {
      if (current.signal.aborted) return;
      if (error instanceof ApiRequestError && error.status === 409) setConflict(true);
      else if (error instanceof ApiRequestError && error.detail?.code === "credential_unavailable") fail(error.message);
      else if (error instanceof ApiRequestError && error.status === 403) fail("当前模式或授权不允许测试，请确认真实模式已启用并重新测试。");
      else if (error instanceof Error && error.message.startsWith("已取消连接测试")) fail(error.message);
      else fail(action === "test" ? "无法获取诊断结果，请检查本地服务。" : "保存失败，请检查配置和服务状态。");
    } finally {
      if (!current.signal.aborted) setPending(null);
    }
  }

  return (
    <div className="space-y-3 text-xs" role="group" aria-label={role === "research" ? "研究模型" : "执行模型"}>
      {consentDialog}
      <fieldset className="space-y-3" disabled={pending === "save" || conflict} onChange={edit}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label>提供方
            <select className="settings-input" value={provider}
              onChange={(event) => { discardKey(); setProvider(event.target.value as ModelSettings["provider"]); }}>
              <option value="openai-compatible">OpenAI 兼容接口</option>
              <option value="codex">Codex CLI</option>
            </select>
          </label>
          <label>模型名称
            <input className="settings-input" value={model} placeholder={compatible ? "填写模型 ID" : "留空使用默认模型"}
              onChange={(event) => setModel(event.target.value)} autoComplete="off" />
          </label>
        </div>
        {compatible ? (
          <>
            <label className="block">服务端点
              <input className="settings-input" type="url" value={endpoint} autoComplete="off"
                onChange={(event) => { discardKey(); setEndpoint(event.target.value); }} />
            </label>
            <label className="block">
              <span className="inline-flex items-center gap-1.5"><KeyRound className="size-3.5 text-ink-muted" />API Key</span>
              <input ref={key} type="password" autoComplete="off" disabled={clear}
                onChange={(event) => { setTestedKey(false); setHasInput(Boolean(event.target.value)); }}
                placeholder={testedKey ? "临时密钥已清除，保存前请重新输入" : reusable ? saved.masked_key + "  留空保留，输入以更换" :
                  isMock ? "仅填演示值，请勿输入真实密钥" : "输入新密钥，或选择不使用凭据"}
                className="settings-input" />
            </label>
            {!isMock && <p className="text-ink-secondary">
              本机服务在保存时将密钥写入系统凭据库。测试连接会向所选端点发送凭据，测试后需重新输入临时密钥。
            </p>}
            <label className="flex items-center gap-2 text-ink-secondary">
              <input type="checkbox" checked={clear} onChange={(event) => {
                discardKey();
                setClear(event.target.checked);
              }} />
              {reusable ? "清除已保存的密钥" : "此端点不使用凭据"}
            </label>
          </>
        ) : (
          <p className="rounded-lg border border-border bg-canvas p-4 leading-6 text-ink-secondary">
            使用宿主机的 Codex CLI 登录。登录失效时请在宿主机重新登录。
            {saved.masked_key && "保存后将移除此角色的兼容接口凭据。"}
          </p>
        )}
      </fieldset>
      {conflict && <ErrorNotice message="配置已变化，请重新读取后核对。" retry={() => void client.invalidateQueries({ queryKey })} />}
      {feedback && <p role={feedback.ok ? "status" : "alert"} className={feedback.ok ? "text-emerald-300" : "text-amber-200"}>
        {feedback.text}</p>}
      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-3">
        {!feedback && !pending && !conflict && saved.revision === written && provider === saved.provider &&
          model === saved.model && endpoint === saved.endpoint && !hasInput && !clear &&
          <span role="status" className="mr-auto text-emerald-300">配置已保存</span>}
        <Button size="sm" disabled={!!pending || conflict} onClick={() => void submit("test")}>
          {pending === "test" ? <LoaderCircle className="size-3.5 animate-spin" /> : <Cable className="size-3.5" />}
          测试连接
        </Button>
        <Button size="sm" variant="primary" disabled={!!pending || conflict} onClick={() => void submit("save")}>
          {pending === "save" ? "保存中…" : "保存配置"}
        </Button>
      </div>
    </div>
  );
}
