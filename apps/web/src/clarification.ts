import type { QueryClient } from "@tanstack/react-query";
import type { Schema } from "./api/contracts";

type Message = Schema["TaskMessage"];
type Task = Schema["TaskDetail"];

export class MissingDeltaError extends Error {}

export interface LiveTurn {
  task_id: string;
  turn_id: string;
  reply_id: string;
  retry_of?: string | null;
  revision: number;
  seq: number;
  text: string;
  reasoning: string;
  stage: string;
  steps: string[];
}

type TurnFrame = Pick<LiveTurn, "task_id" | "turn_id" | "reply_id" | "revision" | "seq">;
type Frame =
  | { kind: "idle"; task_id: string }
  | (LiveTurn & { kind: "snapshot" })
  | (TurnFrame & { kind: "stage" | "text" | "reasoning"; value: string })
  | (TurnFrame & {
      kind: "end";
      status: "completed" | "stopped" | "failed";
      reply: Message | null;
      goal_version?: Task["goal_version"];
    });

// A late REST response must not erase a message already acknowledged by POST or SSE.
export function mergeMessages(server: Message[], cached: Message[] = []) {
  const ids = new Set(server.map(m => m.message_id));
  return [...server, ...cached.filter(m => !ids.has(m.message_id))];
}

export function acceptMessage(client: QueryClient, id: string, message: Message, replacing?: string) {
  client.setQueryData<Message[]>(["messages", id], (rows = []) => {
    const index = rows.findIndex(m => m.message_id === message.message_id || m.message_id === replacing);
    if (index < 0) return [...rows, message];
    const next = [...rows];
    next[index] = message;
    return next.filter((m, i) => i === index || (m.message_id !== message.message_id && m.message_id !== replacing));
  });
}

export function acceptFrame(client: QueryClient, id: string, raw: string) {
  const frame: Frame = JSON.parse(raw);
  if (frame.task_id !== id) return;
  const key = ["clarification", id];
  const current = client.getQueryData<LiveTurn | null>(key);
  const task = client.getQueryData<Task>(["task", id]);
  if (frame.kind === "idle" || frame.kind === "end") {
    if (frame.kind === "end") {
      const reply = frame.reply;
      if (reply) {
        if (current?.turn_id === frame.turn_id && current.reasoning) {
          // Keep public progress in this browser session only, never in the model transcript.
          client.setQueryData(["replyProgress", id, frame.reply_id], current.reasoning);
        }
        client.setQueryData<Message[]>(["messages", id], (rows = []) => {
          if (rows.some(row => row.message_id === frame.reply_id)) return rows;
          const at = rows.findIndex(row => row.message_id === frame.turn_id);
          if (at < 0) return [...rows, reply];
          return [...rows.slice(0, at + 1), reply, ...rows.slice(at + 1)];
        });
      }
      if (current && current.turn_id !== frame.turn_id) return;
      // Block review immediately, even if the durable goal.updated event is still in transit.
      if (frame.goal_version && frame.goal_version.content_hash !==
          client.getQueryData<Schema["GoalCardVersion"]>(["goal", id])?.content_hash) {
        void client.invalidateQueries({ queryKey: ["goal", id] });
        void client.invalidateQueries({ queryKey: ["task", id] });
      }
    }
    if (current || task?.clarification_id) {
      client.setQueryData<Task>(["task", id], old => old && { ...old, clarification_id: null });
      if (frame.kind === "idle") {
        for (const name of ["task", "messages", "goal"]) {
          void client.invalidateQueries({ queryKey: [name, id] });
        }
      }
    }
    client.setQueryData(key, null);
    return;
  }
  if (frame.kind === "snapshot") {
    if (current && (current.revision > frame.revision ||
        (current.turn_id === frame.turn_id && current.seq > frame.seq))) return;
    client.setQueryData(key, { ...frame, steps: frame.steps ?? [frame.stage] });
    return;
  }
  if (!current || current.turn_id !== frame.turn_id || frame.seq <= current.seq) return;
  if (frame.seq !== current.seq + 1 || typeof frame.value !== "string") throw new MissingDeltaError("澄清事件缺失");
  const next = { ...current, seq: frame.seq };
  if (frame.kind === "stage") {
    next.stage = frame.value;
    next.steps = [...current.steps, frame.value];
  } else if (frame.kind === "reasoning") next.reasoning += frame.value;
  else if (frame.kind === "text") next.text += frame.value;
  client.setQueryData(key, next);
}
