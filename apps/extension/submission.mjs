export function instance(address) {
  let url;
  try { url = new URL(address); } catch { /* handled below */ }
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

export function compose({ link, instruction, quote }) {
  const url = cleanLink(link);
  if (!url || url.length > 2048 || url !== link) throw Error("请检查网址，移除敏感参数。");
  if (!instruction.trim()) throw Error("请填写提示词。");
  const text = "来源网址 " + url + "\n\n" + instruction.trim() +
    (quote.trim() ? "\n\n[网页摘录]\n" + quote.trim() : "");
  if (text.length > 50000) throw Error("内容过长，请缩短摘录。");
  return text;
}

export async function matches(receipt, pending) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pending.prompt));
  const hex = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("");
  return receipt.task_id === pending.id.replaceAll("-", "") && receipt.payload_hash === hex;
}
