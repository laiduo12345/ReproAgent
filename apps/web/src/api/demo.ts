export const demoFlowId = "demo-flow";

export function isDemoFlow(id: string) {
  return id === demoFlowId || id.startsWith("demo-new-") || id === "waiting-0" || id === "waiting-4";
}

export const demoActions = {
  prepare_goal: "生成待确认目标",
  prepare_plan: "生成待确认方案",
  pause: "暂停实验",
  resume: "恢复实验",
  complete: "完成实验",
};

export type DemoAction = keyof typeof demoActions;
