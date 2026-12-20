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
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.href !== url.origin + "/")
      throw new Error("请填写工作台地址，不含路径和登录信息。");
    statusText.textContent = "正在连接…";
    localStorage.setItem("last-server", url.origin);
    await window.__TAURI_INTERNALS__.invoke("connect_instance", {address: url.origin});
    setTimeout(() => {
      statusText.textContent = "未能打开工作台，请检查网络和地址。";
      button.disabled = false;
    }, 12000);
  } catch (error) {
    button.disabled = false;
    statusText.textContent = String(error).replace(/^Error: /, "");
  }
};
window.addEventListener("pageshow", event => {
  form.querySelector("button").disabled = false;
  statusText.textContent = "";
  if (!event.persisted && location.hash !== "#choose" && address.value) form.requestSubmit();
});
