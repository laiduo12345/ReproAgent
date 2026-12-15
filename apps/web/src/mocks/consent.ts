import { taskDestinations } from "./model-settings";
import type { ConsentRecord, Grant } from "../OutboundConsent";

export function policy() {
  const { research, execution, scope } = taskDestinations();
  return {
    scope,
    notice: [
      "Research · " + research + " 接收对话、附件片段、目标与环境、公开资料、方案、反馈、阻塞描述和工件摘录，用于澄清、研究和补研。",
      "Execution · " + execution + " 接收方案、目标与环境、复现步骤、验收条件、可写文件路径与片段、检查输出和工件引用，用于执行与修复。",
      "检索 · GitHub 与 Stack Exchange 接收资源标识或目标检索词，并可能读取官方文档。",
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
