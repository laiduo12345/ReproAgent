import { expect, it } from "vitest";
import {
  assertionLabel, experimentSourceLabels, formatCommandDuration, formatCPU, formatDuration, formatFileSize, formatMemory,
  formatUSD, formatUnits, parseUnits, reportConditions, researchModeLabels, ruleModeLabels, systemCheckLabels,
} from "./display";
import { attemptLabels } from "./run-labels";

it("labels experiment policies and rounds only command durations", () => {
  expect(researchModeLabels.auto_discover).toBe("自动研究");
  expect(ruleModeLabels.reference).toBe("独立计算");
  expect(experimentSourceLabels["debian-bookworm"]).toBe("Debian 系统包");
  expect(systemCheckLabels.get("system.runtime")).toBe("运行环境");
  expect([0, 999, 1000, 1236, 1999].map(formatCommandDuration)).toEqual(["< 1 秒", "< 1 秒", "1 秒", "1.24 秒", "2 秒"]);
});

it("formats resource units without treating missing measurements as zero", () => {
  expect([512, 12800, 2621440, 2 ** 30].map(formatFileSize)).toEqual(["512 B", "12.5 KB", "2.5 MB", "1 GB"]);
  expect([null, 0, 200, 1000].map(formatCPU)).toEqual(["—", "0", "0.2", "1"]);
  expect([null, 512 * 2 ** 20, 2 ** 31].map(formatMemory)).toEqual(["—", "512 MiB", "2 GiB"]);
});

it("preserves named assertions and real constraints when summarizing archived reports", () => {
  expect(assertionLabel("system.runtime", 0)).toBe("运行环境");
  expect(assertionLabel("system.unknown", 1)).toBe("系统检查 2");
  expect(assertionLabel("business.1", 0)).toBe("验收项 1");
  expect(assertionLabel("原始结果可复现", 0)).toBe("原始结果可复现");
  expect(reportConditions(["Oracle: csv (" + "a".repeat(64) + ")", "Dependencies: pandas", "只验证本次样本"]))
    .toEqual(["基线依赖 · pandas", "只验证本次样本"]);
});

it("keeps exact wire precision for small charges, execution time and model rates", () => {
  expect(formatUSD(1)).toBe("$0.000001");
  expect(formatUSD(0)).toBe("$0");
  expect(formatDuration(1001)).toBe("1.001 秒");
  for (const places of [3, 6]) {
    for (const value of [0, 1, 1001, 1_000_000_000, Number.MAX_SAFE_INTEGER]) {
      expect(parseUnits(formatUnits(value, places), places)).toBe(value);
    }
  }
});

it("numbers attempts independently per candidate with distinct labels when titles collide", () => {
  const attempts = ["a", "b", "a", "c"].map((candidateId, i) => ({ candidateId, attemptId: String(i) }));
  const names = ["a", "b"].map(candidate_id => ({ candidate_id, title: "保留空值" }));
  expect([...attemptLabels(attempts, names).values()]).toEqual([
    "保留空值（方案 1） · 第 1 次尝试", "保留空值（方案 2） · 第 1 次尝试",
    "保留空值（方案 1） · 第 2 次尝试", "方案 3 · 第 1 次尝试",
  ]);
});
