import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { api, isMock } from "./api/client";
import { Button, ErrorNotice } from "./components";
import { useOutboundConsent } from "./OutboundConsent";
import { GoalConversation } from "./GoalConversation";

export function HomeChat() {
  return <GoalConversation />;
}

export function ManualOrchestratorModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const [symptom, setSymptom] = useState("");
  const [runtime, setRuntime] = useState("Python 3.11 / pandas 2.2.3");
  const [researchMode, setResearchMode] = useState("多方案自动探索");
  const client = useQueryClient();
  const navigate = useNavigate();
  const { ask, consentDialog } = useOutboundConsent("任务", open);
  const create = useMutation({
    retry: false,
    mutationFn: () =>
      api.createTask({
        prompt: [
          title.trim(),
          symptom.trim(),
          runtime.trim() && `运行环境：${runtime.trim()}`,
          `研究模式：${researchMode}`,
        ]
          .filter(Boolean)
          .join("\n"),
      }, ask),
    onSuccess: (task) => {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      setTitle("");
      setSymptom("");
      onClose();
      navigate(`/tasks/${encodeURIComponent(task.id)}/chat`);
    },
  });

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="manual-create-title"
      onClick={onClose}
    >
      <div
        className="w-full max-w-lg overflow-hidden rounded-2xl border border-[#283146] bg-[#11151E] shadow-[0_24px_60px_rgba(0,0,0,0.65)]"
        onClick={(e) => e.stopPropagation()}
      >
        {consentDialog}
        <header className="flex items-center justify-between border-b border-[#1C2230] px-5 py-4">
          <div>
            <h2
              id="manual-create-title"
              className="text-base font-semibold text-[#F3F4F6]"
            >
              通过 Task Orchestrator 新建任务
            </h2>
            <p className="mt-0.5 text-xs text-[#8B94A8]">
              结构化建单入口；你也可以直接回到首页与 Research Agent 对话创建。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="rounded-lg p-1.5 text-[#7C859B] hover:bg-[#1A2030] hover:text-[#F3F4F6]"
          >
            <X className="h-4 w-4" />
          </button>
        </header>

        <div className="space-y-4 p-5">
          {create.isError && <ErrorNotice message={create.error.message} />}

          <label className="block space-y-1.5 text-xs">
            <span className="font-medium text-[#CBD5E1]">任务标题</span>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：pandas CSV 含空值列转 Int64 失败"
              className="h-9 w-full rounded-lg border border-[#252D40] bg-[#151A26] px-3 text-xs text-[#F3F4F6] placeholder:text-[#687187] focus:border-indigo-400/60 focus:outline-none"
            />
          </label>

          <label className="block space-y-1.5 text-xs">
            <span className="font-medium text-[#CBD5E1]">问题现象 / 堆栈</span>
            <textarea
              rows={3}
              value={symptom}
              onChange={(e) => setSymptom(e.target.value)}
              placeholder="粘贴报错信息、期望行为或公开 Issue 链接…"
              className="w-full rounded-lg border border-[#252D40] bg-[#151A26] p-3 text-xs text-[#F3F4F6] placeholder:text-[#687187] focus:border-indigo-400/60 focus:outline-none"
            />
          </label>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block space-y-1.5 text-xs">
              <span className="font-medium text-[#CBD5E1]">运行环境</span>
              <input
                value={runtime}
                onChange={(e) => setRuntime(e.target.value)}
                className="h-9 w-full rounded-lg border border-[#252D40] bg-[#151A26] px-3 font-mono text-xs text-[#E5E7EB] focus:border-indigo-400/60 focus:outline-none"
              />
            </label>
            <label className="block space-y-1.5 text-xs">
              <span className="font-medium text-[#CBD5E1]">研究模式</span>
              <select
                value={researchMode}
                onChange={(event) => setResearchMode(event.target.value)}
                className="h-9 w-full rounded-lg border border-[#252D40] bg-[#151A26] px-2.5 text-xs text-[#E5E7EB] focus:border-indigo-400/60 focus:outline-none"
              >
                <option>多方案自动探索</option>
                <option>指定方案验证</option>
              </select>
            </label>
          </div>
        </div>

        <footer className="flex items-center justify-end gap-2 border-t border-[#1C2230] bg-[#0E121A] px-5 py-3.5">
          <Button size="sm" variant="ghost" onClick={onClose}>
            取消
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={!title.trim() || create.isPending}
            onClick={() => create.mutate()}
          >
            {create.isPending
              ? "提交中…"
              : isMock
                ? "提交草稿（Mock）"
                : "提交草稿"}
          </Button>
        </footer>
      </div>
    </div>
  );
}
