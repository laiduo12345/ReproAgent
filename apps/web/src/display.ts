// Convert the decimal text directly, without rounding fractional seconds or microdollars.
export function parseUnits(value: string, places: number) {
  if (!/^\d+(\.\d+)?$/.test(value)) return NaN;
  const [whole, fraction = ""] = value.split(".");
  if (fraction.length > places) return NaN;
  return Number(whole + fraction.padEnd(places, "0"));
}

export function formatUnits(value: number, places: number) {
  if (!places) return String(value);
  const digits = String(Math.abs(value)).padStart(places + 1, "0");
  const fraction = digits.slice(-places).replace(/0+$/, "");
  return (value < 0 ? "-" : "") + digits.slice(0, -places) + (fraction ? "." + fraction : "");
}

export function taskTitle(task: { title: string; id: string }) {
  return task.title && task.title !== task.id ? task.title : "新对话";
}

export function formatFileSize(bytes: number) {
  if (bytes < 1024) return bytes + " B";
  const power = bytes < 2 ** 20 ? 1 : bytes < 2 ** 30 ? 2 : 3;
  return (bytes / 1024 ** power).toFixed(1).replace(/\.0$/, "") + " " + ["B", "KB", "MB", "GB"][power];
}

export function formatCPU(millicores?: number | null) {
  return millicores == null ? "—" : formatUnits(millicores, 3);
}

export function formatMemory(bytes?: number | null) {
  if (bytes == null) return "—";
  const gib = bytes >= 2 ** 30;
  const value = bytes / (gib ? 2 ** 30 : 2 ** 20);
  return value.toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + (gib ? " GiB" : " MiB");
}

export const formatDuration = (ms: number) => formatUnits(ms, 3) + " 秒";
export const formatUSD = (micros: number) => "$" + formatUnits(micros, 6);
