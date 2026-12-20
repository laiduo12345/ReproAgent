// Non-loopback HTTP origins have getRandomValues but may lack randomUUID,
// SubtleCrypto and async clipboard access. Preserve UUID v4 operation IDs.
export function requestId(): string {
  if (crypto.randomUUID) return crypto.randomUUID();
  const data = crypto.getRandomValues(new Uint8Array(16));
  data[6] = (data[6] & 15) | 64;
  data[8] = (data[8] & 63) | 128;
  const hex = Array.from(data, b => b.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

export async function copyText(text: string) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const input = document.createElement("textarea");
  input.value = text;
  input.style.cssText = "position:fixed;opacity:0;pointer-events:none";
  const focus = document.activeElement;
  document.body.appendChild(input);
  try {
    input.select();
    if (!document.execCommand("copy")) throw new Error("无法复制，请手动选择文字。");
  } finally {
    input.remove();
    if (focus instanceof HTMLElement) focus.focus();
  }
}
