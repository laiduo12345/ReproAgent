import { useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, LockKeyhole, LogOut, Server } from "lucide-react";
import { isShell, session, sessionRequest } from "./api/session";

const inputClass = "w-full rounded-lg border border-border-strong bg-canvas px-3 py-2.5 text-sm outline-none focus:border-indigo-400";
const submitClass = "inline-flex items-center justify-center gap-2 rounded-lg bg-accent px-4 py-2.5 text-sm font-medium text-white hover:bg-accent-hover disabled:opacity-50";
function SwitchInstance() {
  return isShell() ? <a href="https://reproagent.invalid/disconnect" className="text-sm text-accent-text">更换服务器</a> : null;
}

export function InstanceSession({children}:{children:ReactNode}) {
  const query = useQueryClient();
  const [state,setState] = useState<"checking"|"ready"|"login"|"offline">("checking");
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const [retry,setRetry] = useState(0);
  useEffect(() => {
    let pending: AbortController | undefined;
    const signOut = () => {
      query.clear();
      setError("");
      setState("login");
    };
    const check = async (resume = false) => {
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      try {
        const current = await sessionRequest("GET", undefined, controller.signal);
        if (controller.signal.aborted) return;
        if (!current) return signOut();
        setState("ready");
        if (resume) {
          void query.invalidateQueries({refetchType:"active"});
          window.dispatchEvent(new Event("repro:resume"));
        }
      } catch {
        if (!controller.signal.aborted) setState(prev => prev === "ready" ? prev : "offline");
      }
    };
    const resume = () => { if (!document.hidden) void check(true); };
    const validate = () => { if (session()?.mode === "password") void check(); };
    window.addEventListener("repro:logout",signOut);
    window.addEventListener("repro:check",validate);
    window.addEventListener("online",resume);
    document.addEventListener("visibilitychange",resume);
    const interval = window.setInterval(validate, 60_000);
    void check();
    return () => {
      pending?.abort();
      window.clearInterval(interval);
      window.removeEventListener("repro:logout",signOut);
      window.removeEventListener("repro:check",validate);
      window.removeEventListener("online",resume);
      document.removeEventListener("visibilitychange",resume);
    };
  },[query,retry]);

  if (state === "ready") return children;
  return <main className="grid min-h-dvh place-items-center bg-canvas p-6 text-ink">
    <section className="w-full max-w-sm">
      <div className="mb-8 flex items-center gap-3 text-xl font-semibold"><span className="rounded-xl bg-accent p-2.5 text-white"><LockKeyhole size={21}/></span>ReproAgent</div>
      <h1 className="text-2xl font-semibold tracking-tight">{state==="offline"?"暂时无法连接":state==="checking"?"正在检查连接…":"登录工作台"}</h1>
      <p className="my-4 flex items-center gap-2 break-all text-sm text-ink-secondary"><Server className="size-4 shrink-0"/>{location.host}</p>
      {state==="offline" && <button className={submitClass} onClick={()=>setRetry(n=>n+1)}>重新连接</button>}
      {state==="login" && <form className="space-y-4" onSubmit={async event=>{
        event.preventDefault();
        const password = new FormData(event.currentTarget).get("password");
        setBusy(true);setError("");
        try {await sessionRequest("POST",{password}); setState("ready");}
        catch(e){setError(e instanceof Error?e.message:"登录失败，请重试。");}
        finally{setBusy(false);}
      }}>
        <label className="block space-y-2 text-sm"><span>实例密码</span>
          <input className={inputClass} autoComplete="current-password" name="password" required type="password"/>
        </label>
        {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
        <button disabled={busy} className={submitClass+" w-full"}>{busy?"正在登录…":"进入工作台"}<ArrowRight size={16}/></button>
      </form>}
      <div className="mt-5"><SwitchInstance/></div>
    </section>
  </main>;
}

export function AccessSettings() {
  const [info,setInfo] = useState("");
  const [busy,setBusy] = useState(false);
  if (session()?.mode !== "password") return null;
  return <section className="rounded-xl border border-border bg-surface p-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-sm font-semibold text-ink">实例访问 · {location.host}</h2>
      <SwitchInstance/>
      <button type="button" disabled={busy} className="flex items-center gap-2 text-sm text-ink-secondary"
        onClick={()=>{void sessionRequest("DELETE").catch(()=>setInfo("退出失败，请检查连接。"));}}><LogOut size={15}/>退出登录</button>
    </div>
    <details className="mt-3 text-sm text-ink-secondary">
      <summary className="cursor-pointer text-accent-text">修改实例密码</summary>
      <form className="mt-4 grid max-w-md gap-3" onSubmit={async event=>{
        event.preventDefault();
        const form=event.currentTarget, data=new FormData(form);
        if(data.get("new_password")!==data.get("confirm")) return setInfo("两次输入的新密码不一致。");
        setBusy(true);
        try {await sessionRequest("PUT",{password:data.get("password"),new_password:data.get("new_password")});
          form.reset();setInfo("密码已更新，其他客户端需要重新登录。");}
        catch(e){setInfo(e instanceof Error?e.message:"修改失败");}finally{setBusy(false);}
      }}>
        <p>至少 12 个字符。改密后其他设备与插件需重新登录。正在运行的实验将继续。</p>
        {([[ "password","当前密码"],["new_password","新密码"],["confirm","再次输入新密码"]] as const).map(([name,label])=>
          <label key={name}>{label}<input required minLength={12} maxLength={256} className={inputClass+" mt-1"} type="password" name={name} autoComplete={name==="password"?"current-password":"new-password"}/></label>)}
        <button disabled={busy} className={submitClass}>保存新密码</button>
      </form>
    </details>
    {info&&<p role="status" className="mt-3 text-sm text-ink-secondary">{info}</p>}
  </section>;
}
