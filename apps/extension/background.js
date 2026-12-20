import { compose, instance, matches } from "./submission.mjs";
import { forget, recall, remember } from "./remember.mjs";

const store = chrome.storage.session;
let busy = false;

async function request(site, path, { token, body, id } = {}) {
  const headers = { "X-ReproAgent-Extension": chrome.runtime.getURL("").slice(0, -1) };
  if (token) headers.Authorization = "Bearer " + token;
  if (id) headers["X-Submission-ID"] = id;
  if (body) headers["Content-Type"] = "application/json";
  let result;
  try {
    result = await fetch(site + path, {
      method: body ? "POST" : "GET", body: JSON.stringify(body), headers,
      credentials: "omit", redirect: "error", signal: AbortSignal.timeout(15000),
    });
  } catch {
    throw Error("无法连接实例。请检查网络、地址和站点权限。若已发出，请先核对回执。");
  }
  if (result.status === 401) {
    if ((await chrome.storage.local.get("remembered")).remembered === site) await forget();
    else await store.remove("login");
    throw Error("密码错误或登录已失效，请重新输入密码。");
  }
  if (!body && result.status === 404) return null;
  if (!result.ok) {
    const { detail } = await result.json().catch(() => ({}));
    if (result.status === 409 && detail?.code !== "invalid_model_settings") {
      throw Error("提交编号冲突，请核对回执或到工作台检查。");
    }
    // A proxy failure may occur after the task was committed. Keep the original id in that case.
    if (id && (detail?.code === "invalid_model_settings" || [400, 403, 422, 429].includes(result.status))) {
      await store.remove("pending");
    }
    throw Error((typeof detail === "string" ? detail : detail?.message) || "实例拒绝请求，请检查设置和默认模型。");
  }
  return result.json();
}

async function send(message) {
  const site = instance(message.site);
  let { login, pending } = await store.get(["login", "pending"]);
  if (pending && pending.site !== site) throw Error("请先核对此前的提交。");
  const valid = login?.site === site && login.expires > Date.now() / 1000;
  const password = message.password || (!valid && await recall(site));
  if (password) {
    const grant = await request(site, "/api/extension/session", { body: { password } });
    if (!grant.token || !grant.instance_id) throw Error("实例未启用插件登录。");
    login = { site, ...grant };
    await store.set({ login });
    if (message.password) await remember(site, password);
    await chrome.storage.local.set({ site, remembered: site });
  }
  if (login?.site !== site || login.expires <= Date.now() / 1000) {
    throw Error("请先输入此实例的密码。");
  }
  const { token } = login;
  if (pending) {
    if (pending.instance !== login.instance_id) throw Error("此地址的实例已更换，请手动核对。");
    const receipt = await request(site, "/api/extension/submissions/" + pending.id, { token });
    if (receipt) {
      if (!await matches(receipt, pending)) throw Error("回执内容不符，请到工作台检查。");
      return complete(receipt.task_id);
    }
    if (message.action !== "retry" || message.id !== pending.id) {
      return { missing: true, info: "尚无回执。可用原编号重新发送。" };
    }
  } else {
    if (message.action !== "send") throw Error("没有待确认的提交。");
    pending = { site, instance: login.instance_id, id: crypto.randomUUID(), prompt: compose(message) };
    await store.set({ pending, info: "" });
  }
  const task = await request(site, "/api/tasks", {
    token, body: { prompt: pending.prompt }, id: pending.id,
  });
  if (task.id !== pending.id.replaceAll("-", "")) throw Error("任务编号不符，请核对回执。");
  return complete(task.id);
}

async function complete(id) {
  const info = "任务已创建 · " + id.slice(0, 8) + "，可在任意工作台继续。";
  await store.set({ info, pending: null });
  return { done: true, info };
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.url !== chrome.runtime.getURL("popup.html")) return;
  if (busy) { respond({ info: "正在提交，请稍后核对。" }); return; }
  busy = true;
  const operation = message.action === "forget" ? forget().then(() => ({})) : message.action === "dismiss"
    ? store.remove(["pending", "info"]).then(() => ({}))
    : send(message);
  operation.then(respond, e => respond({ error: e.message })).finally(() => { busy = false; });
  return true;
});
