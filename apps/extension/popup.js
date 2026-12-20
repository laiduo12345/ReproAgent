import { cleanLink, compose, instance } from "./submission.mjs";

const $ = id => document.getElementById(id);
let pending, login, remembered, retry = false;

function status(info, error = false) {
  $("status").textContent = info || "";
  $("status").classList.toggle("error", error);
}

function auth() {
  const site = $("site").value;
  $("auth").hidden = remembered === site || (login?.site === site && login.expires > Date.now() / 1000);
  $("forget").hidden = !$("auth").hidden;
  $("password").required = !$("auth").hidden;
}

async function refresh() {
  const state = await chrome.storage.session.get(["pending", "login", "info"]);
  ({ pending, login } = state);
  ({ remembered } = await chrome.storage.local.get("remembered"));
  if (pending) {
    $("site").value = pending.site;
    $("preview").value = pending.prompt;
  }
  $("site").readOnly = !!pending;
  $("compose").hidden = !!pending;
  $("review").hidden = !pending;
  $("cancel").textContent = pending ? "清除记录" : "取消";
  $("send").textContent = pending ? (retry ? "用原编号重发" : "核对回执") : "发送并新建";
  auth();
  $("send").disabled = false;
  return state.info;
}

async function init() {
  $("site").value = (await chrome.storage.local.get("site")).site || "";
  status(await refresh());
  if (pending) return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const link = cleanLink(tab?.url);
  $("link").value = link;
  if (!link) {
    $("notice").textContent = "无法读取此标签页，请手动粘贴网址。";
    return;
  }
  if (link !== tab.url) $("notice").textContent = "已移除疑似凭据，请核对网址。";
  try {
    const [selection] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => window.getSelection()?.toString().trim().slice(0, 12000),
    });
    if (selection.result) {
        $("quote").value = selection.result;
        if (selection.result.length > 3000)
          $("notice").textContent = "长选区最多保留前 12000 个字符，首次澄清可能只读开头。请精简摘录。";
      $("selection").hidden = false;
    }
  } catch { /* Restricted pages can still be submitted by URL. */ }
}

$("site").oninput = () => { $("password").value = ""; auth(); };
$("forget").onclick = async () => {
  await chrome.runtime.sendMessage({ action: "forget" });
  await refresh();
  status("已忘记实例密码。");
};
$("cancel").onclick = async () => {
  if (pending && !confirm("请先在工作台核对。清除记录不会撤销已提交的任务，再次发送可能重复。")) return;
  await chrome.runtime.sendMessage({ action: "dismiss" });
  window.close();
};
document.querySelector("form").onsubmit = async event => {
  event.preventDefault();
  if ($("send").disabled) return;
  $("send").disabled = $("cancel").disabled = true;
  try {
    const site = instance($("site").value);
    $("site").value = site;
    const data = { link: cleanLink($("link").value), instruction: $("instruction").value, quote: $("quote").value };
    if (!pending) {
      if (data.link && data.link !== $("link").value) {
        $("link").value = data.link;
        throw Error("网址已规范化并移除疑似凭据，请核对后再次发送。");
      }
      compose(data);
    }
    const url = new URL(site);
    const origins = [url.protocol + "//" + url.hostname + "/*"];
    if (!await chrome.permissions.request({ origins })) throw Error("尚未授权访问实例。");
    status("正在联系实例…");
    const password = $("auth").hidden ? "" : $("password").value;
    $("password").value = "";
    const response = await chrome.runtime.sendMessage({
      site, password, ...data, id: pending?.id, action: pending ? (retry ? "retry" : "verify") : "send",
    });
    retry = !!response.missing;
    await refresh();
    status(response.info || response.error, !!response.error);
    if (response.done) {
      $("compose").hidden = $("send").hidden = true;
      $("cancel").textContent = "完成";
    }
  } catch (error) {
    status(error.message, true);
  } finally {
    $("send").disabled = $("cancel").disabled = false;
  }
};
void init();
