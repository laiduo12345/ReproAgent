import { copyText } from "./lan";
import { useMemo, useState } from "react";
import { Check, Copy, FileCode2 } from "lucide-react";

interface ParsedDiffRow {
  type: "meta" | "hunk" | "added" | "removed" | "context";
  oldLine: string;
  newLine: string;
  marker: string;
  content: string;
}

function parseDiff(diff: string): {
  fileName: string;
  addedCount: number;
  removedCount: number;
  rows: ParsedDiffRow[];
} {
  if (!diff.trim()) {
    return { fileName: "无变更", addedCount: 0, removedCount: 0, rows: [] };
  }
  const rawLines = diff.split(/\r?\n/);
  let fileName = "workspace.patch";
  let oldFileName = fileName;
  const fileNames = new Set<string>();
  let oldNum = 1;
  let newNum = 1;
  let oldRemaining = 0;
  let newRemaining = 0;
  let addedCount = 0;
  let removedCount = 0;
  const rows: ParsedDiffRow[] = [];

  for (const line of rawLines) {
    if (!line) continue;
    if (
      /^(diff --git |index |new file mode |deleted file mode |old mode |new mode |similarity index |rename from |rename to |Binary files |GIT binary patch|\\ No newline)/.test(
        line,
      )
    ) {
      rows.push({ type: "meta", oldLine: "", newLine: "", marker: "", content: line });
      continue;
    }
    // Hunk content can itself begin with "++ " or "-- ".
    const inHunk = oldRemaining > 0 || newRemaining > 0;
    if (!inHunk && line.startsWith("+++ ")) {
      fileName = line.replace(/^\+\+\+\s+(b\/)?/, "").trim() || fileName;
      if (fileName === "/dev/null") fileName = oldFileName;
      fileNames.add(fileName);
      rows.push({
        type: "meta",
        oldLine: "",
        newLine: "",
        marker: "",
        content: line,
      });
      continue;
    }
    if (!inHunk && line.startsWith("--- ")) {
      oldFileName = line.replace(/^---\s+(a\/)?/, "").trim();
      oldNum = 1;
      newNum = 1;
      rows.push({
        type: "meta",
        oldLine: "",
        newLine: "",
        marker: "",
        content: line,
      });
      continue;
    }
    if (line.startsWith("@@")) {
      const m = line.match(/@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@/);
      if (m) {
        oldNum = Number(m[1]);
        oldRemaining = Number(m[2] ?? 1);
        newNum = Number(m[3]);
        newRemaining = Number(m[4] ?? 1);
      }
      rows.push({
        type: "hunk",
        oldLine: "···",
        newLine: "···",
        marker: "",
        content: line,
      });
      continue;
    }
    if (inHunk) {
      if (!line.startsWith("+")) oldRemaining--;
      if (!line.startsWith("-")) newRemaining--;
    }
    if (line.startsWith("+")) {
      addedCount += 1;
      rows.push({
        type: "added",
        oldLine: "",
        newLine: String(newNum++),
        marker: "+",
        content: line.slice(1),
      });
    } else if (line.startsWith("-")) {
      removedCount += 1;
      rows.push({
        type: "removed",
        oldLine: String(oldNum++),
        newLine: "",
        marker: "-",
        content: line.slice(1),
      });
    } else {
      rows.push({
        type: "context",
        oldLine: String(oldNum++),
        newLine: String(newNum++),
        marker: " ",
        content: line.startsWith(" ") ? line.slice(1) : line,
      });
    }
  }
  return {
    fileName: fileNames.size > 1 ? `${fileNames.size} 个文件` : fileName,
    addedCount,
    removedCount,
    rows,
  };
}

export function CodeDiffViewer({ diff }: { diff: string }) {
  const [copyLabel, setCopyLabel] = useState("复制补丁");
  const parsed = useMemo(() => parseDiff(diff), [diff]);

  const handleCopy = async () => {
    try {
      await copyText(diff);
      setCopyLabel("已复制");
    } catch {
      setCopyLabel("请手动复制");
    }
    window.setTimeout(() => setCopyLabel("复制补丁"), 2000);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden border-t border-border bg-terminal">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1A202D] bg-[#0F131C] px-3 py-2">
        <div className="flex min-w-0 flex-1 items-center gap-2 whitespace-nowrap">
          <FileCode2 className="h-3.5 w-3.5 shrink-0 text-indigo-400" aria-hidden="true" />
          <span className="truncate font-mono text-xs font-medium text-[#E5E7EB]">
            {parsed.fileName}
          </span>
          <span className="rounded bg-emerald-500/12 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300 tabular-nums">
            +{parsed.addedCount}
          </span>
          <span className="rounded bg-rose-500/12 px-1.5 py-0.5 font-mono text-[10px] font-medium text-rose-300 tabular-nums">
            -{parsed.removedCount}
          </span>
        </div>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md whitespace-nowrap border border-[#242B3D] bg-[#141925] px-2 text-[11px] text-[#9CA3B4] transition-colors hover:text-[#E5E7EB]"
        >
          {copyLabel === "已复制" ? (
            <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
          ) : (
            <Copy className="h-3 w-3" aria-hidden="true" />
          )}
          <span>{copyLabel}</span>
        </button>
      </div>

      <div
        tabIndex={0}
        aria-label="Unified Diff"
        className="min-h-44 flex-1 overflow-auto font-mono text-[12px] leading-[1.65]"
      >
        {parsed.rows.length > 0 ? (
          <table className="w-full border-collapse">
            <tbody>
              {parsed.rows.map((row, idx) => {
                const rowClass =
                  row.type === "added"
                    ? "bg-emerald-500/10 text-emerald-200"
                    : row.type === "removed"
                      ? "bg-rose-500/10 text-rose-200"
                      : row.type === "hunk"
                        ? "bg-indigo-500/10 text-indigo-300"
                        : row.type === "meta"
                          ? "bg-[#0D1119] text-ink-secondary"
                          : "text-[#C5CEDF]";
                const markerClass =
                  row.type === "added"
                    ? "text-emerald-400"
                    : row.type === "removed"
                      ? "text-rose-400"
                      : "text-[#586278]";
                return (
                  <tr key={idx} className={rowClass}>
                    <td className="w-9 select-none border-r border-[#1B2230] px-2 py-0.5 text-right text-[11px] text-ink-secondary tabular-nums">
                      {row.oldLine}
                    </td>
                    <td className="w-9 select-none border-r border-[#1B2230] px-2 py-0.5 text-right text-[11px] text-ink-secondary tabular-nums">
                      {row.newLine}
                    </td>
                    <td
                      className={`w-5 select-none px-1.5 py-0.5 text-center font-semibold ${markerClass}`}
                    >
                      {row.marker}
                    </td>
                    <td className="whitespace-pre py-0.5 pr-4">{row.content || " "}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <div className="flex h-48 items-center justify-center text-xs text-ink-secondary">
            暂无文件改动
          </div>
        )}
      </div>
    </div>
  );
}
