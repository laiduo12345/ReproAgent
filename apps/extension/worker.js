// New entry URL so in-place upgrades cannot resume the 0.2.5 background.js worker.
import { compose, instance, matches } from "./submission.mjs";
import { forget, recall, remember } from "./remember.mjs";

const store = chrome.storage.session;
const sessionPath = "/api/extension/session";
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
  } catch (error) {
    throw Error(error.name === "TimeoutError" ? "连接超时，请检查主机是否在线。" :
      "无法连接工作台，请检查地址、网络和多端访问设置。");
  }
  const data = await result.json().catch(() => null);
  if (!result.ok) {
    const detail = data?.detail;
    if (!body && result.status === 404 && detail === "没有提交记录。") return null;
    const reason = typeof detail === "string" ? detail : detail?.message;
    const hint = {
      401: "实例密码错误，请重新输入。",
      403: "主机拒绝访问，请检查多端访问地址和插件权限。",
      404: "未找到工作台接口，请检查地址和主机版本。",
      429: "尝试次数过多，请稍后重试。",
    }[result.status];
    const message = path === sessionPath && hint ? hint : reason || hint || "工作台请求失败（HTTP " + result.status + "）。";
    throw Object.assign(Error(message), { status: result.status, code: detail?.code });
  }
  if (!data) throw Error("工作台返回了无效响应，请核对地址。");
  return data;
}

async function authenticate(site, password, save) {
  if (!password) throw Error("请输入实例密码。");
  let grant;
  try {
    grant = await request(site, sessionPath, { body: { password } });
  } catch (error) {
    if (!save && error.status === 401) {
      await forget();
      throw Error("登录已失效，请使用当前实例密码重新登录。");
    }
    throw error;
  }
  if (!grant.token || !grant.instance_id || !(grant.expires > Date.now() / 1000)) {
    throw Error("未获得有效登录凭据，请检查主机版本与多端访问设置。");
  }
  if (save) {
    await remember(site, password);
    await chrome.storage.local.set({ site, remembered: site });
  }
  const login = { site, ...grant };
  await store.set({ login });
  return login;
}

async function restore(site) {
  const password = await recall(site).catch(() => "");
  if (!password) {
    await forget();
    throw Error("无法读取已保存的凭据，请重新登录。");
  }
  return authenticate(site, password, false);
}

async function submit(site, message, login, pending) {
  if (pending) {
    if (pending.instance !== login.instance_id) throw Error("此地址的实例已更换，请手动核对。");
    const path = "/api/extension/submissions/" + pending.id;
    const receipt = await request(site, path, { token: login.token });
    if (receipt) {
      if (!await matches(receipt, pending)) throw Error("回执内容不符，请到工作台检查。");
      return complete(receipt.task_id);
    }
    if (message.action !== "retry" || message.id !== pending.id) {
      return { missing: true, info: "主机尚无回执，可使用原编号重发。" };
    }
  } else {
    if (message.action !== "send") throw Error("没有待核对的提交。");
    pending = { site, instance: login.instance_id, id: crypto.randomUUID(), prompt: compose(message) };
    await store.set({ pending });
  }
  let task;
  try {
    task = await request(site, "/api/tasks", {
      token: login.token, body: { prompt: pending.prompt }, id: pending.id,
    });
  } catch (error) {
    // A lost reply, duplicate ID or gateway failure can follow a committed task.
    if ([400, 403, 404, 422, 429].includes(error.status) ||
        error.code === "invalid_model_settings" || error.code?.startsWith("credential_")) {
      await store.remove("pending");
    }
    throw error;
  }
  if (task.id !== pending.id.replaceAll("-", "")) throw Error("返回的任务编号不符，请核对回执。");
  return complete(task.id);
}

async function complete(id) {
  const info = "任务已创建 · " + id.slice(0, 8);
  await store.set({ pending: null, outcome: { info } });
  return { done: true, id, info };
}

async function handle(message) {
  if (message.action === "forget") {
    await forget();
    await store.remove("outcome");
    return {};
  }
  if (message.action === "dismiss") {
    await store.remove(["pending", "outcome"]);
    return {};
  }
  const site = instance(message.site);
  const { login, pending } = await store.get(["login", "pending"]);
  if (pending && pending.site !== site) throw Error("请先核对此前的提交。");
  if (message.action === "login") {
    await authenticate(site, message.password, true);
    await store.remove("outcome");
    return {};
  }
  const saved = await chrome.storage.local.get("remembered");
  if (saved.remembered !== site) throw Error("请先登录此工作台。");
  await store.remove("outcome");
  const valid = login?.site === site && login.expires > Date.now() / 1000;
  const grant = valid ? login : await restore(site);
  try {
    return await submit(site, message, grant, pending);
  } catch (error) {
    if (error.status !== 401 || !valid) throw error;
    // A revoked token does not necessarily mean the saved password is wrong.
    await store.remove("login");
    if (!pending) await store.remove("pending"); // the server rejected this POST before creation
    const renewed = await restore(site);
    if (renewed.instance_id !== grant.instance_id) throw Error("工作台实例已变化，请核对地址后再提交。");
    return submit(site, message, renewed, pending);
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.url !== chrome.runtime.getURL("popup.html")) return;
  if (busy) { respond({ error: "上一项操作仍在进行，请稍后核对。" }); return; }
  busy = true;
  handle(message).catch(async error => {
    const result = { error: error.message };
    if (["send", "verify", "retry"].includes(message.action)) await store.set({ outcome: result });
    return result;
  }).then(respond, () => respond({ error: "无法保存提交状态，请到工作台确认。" }))
    .finally(() => { busy = false; });
  return true;
});
