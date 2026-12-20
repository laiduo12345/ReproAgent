export function instance(address) {
  let url;
  const text = address.trim();
  try { url = new URL(text.includes("://") ? text : "http://" + text); } catch { /* handled below */ }
  if (!url || !["http:", "https:"].includes(url.protocol) || url.port === "0" || url.href !== url.origin + "/") {
    throw Error("请输入工作台根地址，不含路径、密码或查询参数。");
  }
  return url.origin;
}

export function cleanLink(value) {
  let url;
  try { url = new URL(value); } catch { return ""; }
  if (!["https:", "http:"].includes(url.protocol)) return "";
  url.username = url.password = "";
  const sensitive = /token|auth|secret|password|signature|api[_-]?key|credential|^key$|^code$|^sig$|^session/i;
  for (const key of [...url.searchParams.keys()]) {
    if (sensitive.test(key)) url.searchParams.delete(key);
  }
  if (sensitive.test(url.hash) && url.hash.includes("=")) url.hash = "";
  return url.href;
}

export function compose({ link, instruction = "", quote = "" }) {
  const url = cleanLink(link);
  if (!url) throw Error("请填写有效的 HTTP 或 HTTPS 网页地址。");
  if (url.length > 2048) throw Error("网址超过 2048 个字符，请使用更短的永久链接。");
  if (url !== link) throw Error("请检查网址，移除敏感参数。");
  const text = ["来源网址 " + url, instruction.trim(), quote.trim() && "[网页摘录]\n" + quote.trim()]
    .filter(Boolean).join("\n\n");
  if (text.length > 50000) throw Error("内容过长，请缩短摘录。");
  return text;
}

export async function matches(receipt, pending) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pending.prompt));
  const hex = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("");
  return receipt.task_id === pending.id.replaceAll("-", "") && receipt.payload_hash === hex;
}
