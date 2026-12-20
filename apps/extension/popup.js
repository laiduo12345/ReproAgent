import { cleanLink, compose, instance } from "./submission.mjs";

const $ = id => document.getElementById(id);
let site = "", pending, retryId, busy = false, captured = false;

function status(text = "", kind = "") {
  $("status").className = kind;
  $("status").textContent = text;
}

function screen(id) {
  for (const name of ["auth", "task", "success"]) $(name).hidden = name !== id;
  $("settings").hidden = id === "auth";
  status();
}

function connection() {
  screen("auth");
  $("manage").hidden = !site;
  $("back").textContent = pending ? "返回核对" : "返回新建任务";
  $("password").value = "";
  $("site").readOnly = !!pending;
}

async function capturePage() {
  if (captured) return;
  captured = true;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const link = cleanLink(tab?.url);
  if (!link) {
    $("notice").textContent = "无法读取此页面，请粘贴网页地址。";
    return;
  }
  $("link").value = link;
  if (link !== tab.url) $("notice").textContent = "已清理网址，请核对后发送。";
  try {
    const [selection] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => window.getSelection()?.toString().trim().slice(0, 12000),
    });
    if (selection?.result) {
      $("quote").value = selection.result;
      $("selection").hidden = false;
      if (selection.result.length > 3000)
        $("notice").textContent = "选区最多保留 12000 字，首次澄清只读开头。请核对摘录。";
    }
  } catch { /* Restricted pages may provide a URL but no selection. */ }
}

async function showTask() {
  screen("task");
  $("host").textContent = new URL(site).host;
  $("settings").title = "连接设置 · " + site;
  $("taskTitle").textContent = pending ? "核对创建结果" : "新建任务";
  $("review").hidden = !pending;
  $("compose").hidden = !!pending;
  $("link").required = !pending;
  $("preview").value = pending?.prompt || "";
  $("send").querySelector("span").textContent = pending
    ? (retryId === pending.id ? "用原编号重发" : "核对回执") : "发送并新建";
  if (!pending) await capturePage();
}

async function refresh(previous = false) {
  const saved = await chrome.storage.local.get(["site", "remembered"]);
  const state = await chrome.storage.session.get(["pending", "outcome"]);
  pending = state.pending;
  $("site").value = pending?.site || saved.site || "";
  site = saved.remembered === $("site").value ? saved.remembered : "";
  if (!site) return connection();
  await showTask();
  if (previous && state.outcome && !pending) {
    const { error, info } = state.outcome;
    status(error ? "上次发送失败 · " + error : "上次发送 · " + info, error ? "error" : "");
  }
}

async function run(action) {
  if (busy) return;
  busy = true;
  const controls = document.querySelectorAll("button, input, textarea");
  controls.forEach(el => { el.disabled = true; });
  try {
    await action();
  } catch (error) {
    status(error.message, "error");
  } finally {
    controls.forEach(el => { el.disabled = false; });
    busy = false;
  }
}

async function authorize(address) {
  const url = new URL(address);
  const origins = [url.protocol + "//" + url.hostname + "/*"];
  if (!await chrome.permissions.request({ origins })) throw Error("未获站点授权，请允许扩展访问此工作台。");
}

async function message(data) {
  const result = await chrome.runtime.sendMessage(data);
  if (!result) throw Error("扩展后台未响应，请重新打开插件核对。");
  return result;
}

$("auth").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const address = instance($("site").value);
    $("site").value = address;
    status("正在测试连接…", "wait");
    await authorize(address);
    const result = await message({ action: "login", site: address, password: $("password").value });
    $("password").value = "";
    if (result.error) throw Error("登录失败 · " + result.error);
    await refresh();
    status("连接成功，已记住地址和密码。");
  });
};

$("task").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const data = pending ? { action: retryId === pending.id ? "retry" : "verify", id: pending.id }
      : { action: "send", link: cleanLink($("link").value.trim()),
          instruction: $("instruction").value, quote: $("quote").value };
    if (!pending) {
      if (data.link && data.link !== new URL($("link").value.trim()).href) {
        $("link").value = data.link;
        throw Error("已移除疑似凭据，请核对网址后再次发送。");
      }
      compose(data);
    }
    status(pending ? "正在核对回执…" : "正在创建任务…", "wait");
    await authorize(site);
    const result = await message({ ...data, site });
    retryId = result.missing ? pending?.id : null;
    if (result.done) {
      pending = null;
      screen("success");
      $("taskId").textContent = result.id;
      return;
    }
    await refresh();
    if (result.error) throw Error((pending ? "创建结果待核对 · " : "创建失败 · ") + result.error);
    status(result.info);
  });
};

$("settings").onclick = connection;
$("back").onclick = () => run(() => refresh());
$("forget").onclick = () => run(async () => {
  const result = await message({ action: "forget" });
  if (result.error) throw Error(result.error);
  await refresh();
  status("已清除保存的密码。");
});
$("dismiss").onclick = () => run(async () => {
  if (!confirm("请在工作台确认任务状态。清除记录不会撤销已提交的任务，再次发送可能重复。")) return;
  const result = await message({ action: "dismiss" });
  if (result.error) throw Error(result.error);
  await refresh();
});
$("finish").onclick = () => window.close();
$("site").oninput = () => { $("password").value = ""; status(); };
$("link").oninput = () => { $("notice").textContent = ""; status(); };
chrome.storage.onChanged.addListener((changes, area) => {
  // The original popup can close while the service worker finishes a request.
  if (!busy && area === "session" && (changes.outcome?.newValue || changes.login?.newValue))
    run(() => refresh(true));
});
run(() => refresh(true));
