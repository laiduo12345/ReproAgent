import { taskDestinations } from "./model-settings";
import type { ConsentRecord, Grant } from "../OutboundConsent";

export function policy() {
  const { research, execution, scope } = taskDestinations();
  return {
    scope,
    notice: [
      "Research · " + research + " 接收对话、附件片段和公开资料，用于澄清与研究。",
      "Execution · " + execution + " 接收方案、文件片段和检查输出，用于执行与修复。",
      "检索 · GitHub 与 Stack Overflow 接收公开链接或目标关键词，并可能读取官方文档。",
      "每个任务最多 20 次模型或资料请求，失败和重试也计入。",
    ].join("\n"),
    limit: 20,
  };
}

export function consentFor(grant?: Grant): ConsentRecord {
  if (!grant) return { state: "offline" };
  const state = grant.scope !== policy().scope ? "mismatch"
    : grant.used >= grant.limit ? "exhausted" : "active";
  return { ...grant, state };
}
