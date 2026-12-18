import { expect, it } from "vitest";
import { formatCPU, formatDuration, formatFileSize, formatMemory, formatUSD, formatUnits, parseUnits } from "./display";
import { attemptLabels } from "./run-labels";

it("formats resource units without treating missing measurements as zero", () => {
  expect([512, 12800, 2621440, 2 ** 30].map(formatFileSize)).toEqual(["512 B", "12.5 KB", "2.5 MB", "1 GB"]);
  expect([null, 0, 200, 1000].map(formatCPU)).toEqual(["—", "0", "0.2", "1"]);
  expect([null, 512 * 2 ** 20, 2 ** 31].map(formatMemory)).toEqual(["—", "512 MiB", "2 GiB"]);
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
