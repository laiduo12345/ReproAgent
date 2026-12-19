export type Access = { mode:"local" } | { mode:"password"; instance_id:string; csrf:string; expires:number };
let access: Access | null = null;

export const isShell = () => "__TAURI_INTERNALS__" in window;
export const session = () => access;
export function localKey(key: string) {
  return access?.mode === "password" ? access.instance_id + ":" + key : key;
}
export function authorized(init?: RequestInit) {
  if (access?.mode !== "password" || !init?.method || /^(GET|HEAD)$/i.test(init.method)) return init;
  const headers = new Headers(init.headers);
  headers.set("X-CSRF-Token", access.csrf);
  return { ...init, headers };
}

export function expired() {
  if (access?.mode === "password") {
    access = null;
    window.dispatchEvent(new Event("repro:logout"));
  }
}

export async function sessionRequest(method: "GET"|"POST"|"PUT"|"DELETE", body?: object, signal?: AbortSignal) {
  const path = method === "PUT" ? "/api/settings/access-password" : "/api/session";
  const response = await fetch(path, authorized({
    method, signal, cache:"no-store",
    ...(body ? {headers: {"Content-Type":"application/json"}, body:JSON.stringify(body)} : {}),
  }));
  if (response.status === 401 && method === "GET" || method === "DELETE" && (response.ok || response.status === 401)) {
    expired();
    return null;
  }
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "请检查地址和登录信息。");
  if (signal?.aborted) throw new DOMException("cancelled","AbortError");
  if (result.mode !== "password" && result.mode !== "local") throw new Error("服务器未提供工作台会话。");
  access = result as Access;
  return access;
}
