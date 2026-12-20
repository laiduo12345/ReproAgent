export const researchModeLabels = { auto_discover: "自动研究", specified: "验证指定方案" };
export const ruleModeLabels = { explicit: "明确答案", reference: "独立计算", exploratory: "运行后补充检查" };
export const experimentSourceLabels = {
  pypi: "PyPI 依赖源（预编译 wheel）",
  "debian-bookworm": "Debian 系统包",
  apt: "Debian 系统包",
};

export const systemCheckLabels = new Map([
  ["system.runtime", "运行环境"],
  ["system.fixed", "固定依赖"],
  ["system.files", "文件变更"],
  ["system.dependencies", "依赖变更"],
  ["system.variables", "环境变量变更"],
  ["system.trigger", "原始故障消失"],
  ["system.repeat", "补充检查后复跑"],
]);

export function assertionLabel(id: string, index: number, layer?: "system" | "business" | null) {
  if (layer === "system" || id.startsWith("system.")) {
    return systemCheckLabels.get(id) ?? "系统检查 " + (index + 1);
  }
  // Older reports use descriptive assertion names to align baseline and repair results.
  return layer === "business" || id.startsWith("business.") ? "验收项 " + (index + 1) : id;
}

export function reportConditions(lines: string[]) {
  return lines.filter(line => !/^Oracle: .+ \([a-f0-9]{64}\)$/i.test(line))
    .map(line => line.replace(/^Image: /, "镜像 · ").replace(/^Dependencies: /, "基线依赖 · "));
}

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
export const formatCommandDuration = (ms: number) => ms < 1000 ? "< 1 秒" : formatDuration(Math.round(ms / 10) * 10);
export const formatUSD = (micros: number) => "$" + formatUnits(micros, 6);
