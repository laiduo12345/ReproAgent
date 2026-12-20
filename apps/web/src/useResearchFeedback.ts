import { requestId } from "./lan";
import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";

type Command = Schema["ResearchFeedback"];
type Candidate = Schema["CandidateSolution"];

export function useResearchFeedback(task: Schema["TaskDetail"], key: string, clearSelection: () => void) {
  const client = useQueryClient();
  const [form, setForm] = useState<{ key: string; candidate?: Candidate } | null>(null);
  const intent = useRef<{ body: string; id: string } | null>(null);
  const [accepted, setAccepted] = useState<Schema["ResearchReceipt"] | null>(null);
  const [conflict, setConflict] = useState(false);
  const { id } = task;
  const mutation = useMutation({
    retry: false,
    networkMode: "always",
    mutationFn: async (command: Command) => {
      const receipt = await api.researchFeedback(id, command);
      const waiting = receipt.status === "WAITING_USER" && receipt.job_id === null;
      const valid = command.action === "revise_goal"
        ? waiting && receipt.waiting_reason === "confirm_goal"
        : (waiting && receipt.waiting_reason === "budget_exhausted") ||
          (receipt.status === "RESEARCHING" && !receipt.waiting_reason && !!receipt.job_id);
      if (!valid || receipt.task_id !== id || receipt.revision !== command.expected_revision + 1) {
        throw new Error("补研回执与请求不一致");
      }
      return receipt;
    },
    onSuccess: receipt => {
      // A replay may return the original receipt after another version was published.
      // Only the fresh task query can advance the workspace.
      setAccepted(receipt);
      setForm(null);
    },
    onError: error => {
      if (error instanceof ApiRequestError && error.status === 409) {
        setForm(null);
        setConflict(true);
        intent.current = null;
      }
    },
    onSettled: async () => {
      const keys = ["task", "plan", "goal", "messages", "research-outcome", "research-versions", "approvals", "budget"];
      await Promise.all([
        ...keys.map(name => client.invalidateQueries({ queryKey: [name, id] })),
        client.invalidateQueries({ queryKey: ["tasks"] }),
        client.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    },
  });

  // The review key includes the revision and the exact draft or unanswered job.
  if (form && form.key !== key) setForm(null);
  const waitingForTask = !!accepted && task.revision < accepted.revision;
  const busy = mutation.isPending || waitingForTask;
  function open(candidate?: Candidate) {
    if (busy) return;
    mutation.reset();
    setConflict(false);
    setForm({ key, candidate });
  }
  function submit(input: Omit<Command, "command_id" | "goal_version" | "expected_revision">) {
    if (busy || form?.key !== key || !task.goal_version) return;
    const body = { ...input, goal_version: task.goal_version, expected_revision: task.revision };
    const serialized = JSON.stringify(body);
    if (intent.current?.body !== serialized) intent.current = { body: serialized, id: requestId() };
    clearSelection();
    mutation.mutate({ ...body, command_id: intent.current.id });
  }
  const error = mutation.error;
  const message = error instanceof ApiRequestError && error.status === 403
    ? "请核对任务的外发授权。" + error.message
    : error instanceof ApiRequestError && error.status === 422
      ? "请核对补充要求和所选方案后重新提交。"
      : error ? "未能核实补研回执。请核对任务状态，若尚未受理可重试。" : null;
  return { form, open, close: () => setForm(null), submit, busy, message, conflict, waitingForTask,
    receipt: accepted?.revision === task.revision ? accepted : null };
}

export type ResearchFeedback = ReturnType<typeof useResearchFeedback>;
