const form = document.querySelector("form");
const address = document.querySelector("input");
const statusText = document.querySelector("#message");
address.value = localStorage.getItem("last-server") || "";
form.onsubmit = async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  try {
    button.disabled = true;
    const url = new URL(address.value.trim());
    if (url.protocol !== "https:" || url.username || url.password || url.href !== url.origin + "/")
      throw new Error("请填写 HTTPS 站点地址，不含路径和登录信息。");
    statusText.textContent = "正在连接…";
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    let probe;
    try {
      const response = await fetch(url.origin + "/api/health", {
        credentials: "omit", redirect: "error", signal: controller.signal,
      });
      probe = response.ok && await response.json().catch(() => null);
    } catch {
      if (controller.signal.aborted || !navigator.onLine)
        throw Error("连接超时，请检查网络与实例地址是否可达。");
      throw Error("未能建立安全连接，请检查证书信任、域名与服务地址。");
    } finally {
      clearTimeout(timer);
    }
    if (probe?.workbench !== 1) throw Error("该站点未提供兼容的 ReproAgent 工作台，请检查地址或升级服务。");
    localStorage.setItem("last-server", url.origin);
    await window.__TAURI_INTERNALS__.invoke("connect_instance", {address: url.origin});
    setTimeout(() => {
      statusText.textContent = "未能打开工作台，请检查网络、证书和地址。";
      button.disabled = false;
    }, 12000);
  } catch (error) {
    button.disabled = false;
    statusText.textContent = String(error).replace(/^Error: /, "");
  }
};
window.addEventListener("pageshow", () => {
  form.querySelector("button").disabled = false;
  statusText.textContent = "";
});
