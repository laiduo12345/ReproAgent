import { useEffect, useRef, useState } from "react";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, ApiRequestError, isMock } from "./api/client";
import { goalReference, mergeEvents, type Schema } from "./api/contracts";
import { taskPath } from "./api/task-navigation";

function sameVersion(a: Schema["VersionRef"], b?: Schema["VersionRef"] | null) {
  return (
    a.object_id === b?.object_id && a.version === b.version && a.content_hash === b.content_hash
  );
}

export function useResearchProgress(id: string, researching: boolean) {
  const client = useQueryClient();
  const [events, setEvents] = useState<Schema["ResearchProgress"][]>([]);
  useEffect(() => {
    if (!researching || isMock || typeof EventSource === "undefined") return;
    const stream = new EventSource(api.eventStreamUrl(id, 0));
    const taskKey = ["task", id];
    let timer: number | undefined;
    function refresh() {
      timer = undefined;
      void client.invalidateQueries({ queryKey: ["plan", id] });
      void client.invalidateQueries({ queryKey: taskKey });
    }
    stream.onmessage = ({ data }) => {
      const event: Schema["TaskEvent"] = JSON.parse(data);
      if (event.task_id !== id) return;
      if (event.type === "research.progress") {
        setEvents((previous) =>
          mergeEvents(previous, [event])
            .filter((item): item is Schema["ResearchProgress"] => item.type === "research.progress")
            .slice(-8),
        );
      }
      if (event.type === "task.status_changed") {
        // Replay restores activity, but the task query already includes earlier revisions.
        const current = client.getQueryData<Schema["TaskDetail"]>(taskKey);
        if (current && event.payload.revision <= current.revision) return;
      } else if (event.type !== "plan.updated") {
        return;
      }
      // The worker publishes the plan and its new task state together.
      if (timer === undefined) timer = window.setTimeout(refresh, 80);
    };
    return () => {
      stream.close();
      window.clearTimeout(timer);
    };
  }, [client, id, researching]);
  return events;
}

async function optionalResource<T>(request: Promise<T>) {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiRequestError && error.status === 404) return null;
    throw error;
  }
}

export function useResearchReview(task: Schema["TaskDetail"]) {
  const { id } = task;
  const client = useQueryClient();
  const navigate = useNavigate();
  const beforeGoal = task.status === "CREATED" || task.waiting_reason === "confirm_goal";
  const researching = task.status === "RESEARCHING";
  const pendingReview = task.status === "WAITING_USER" && task.waiting_reason === "confirm_package";
  const updatingTask = useIsFetching({ queryKey: ["task", id], exact: true }) > 0;

  const wasResearching = useRef(researching);
  useEffect(() => {
    if (wasResearching.current && !researching) {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
    }
    wasResearching.current = researching;
  }, [client, researching]);

  // TaskLayout polls the task. The worker publishes the draft and changes
  // the task status in one transaction, so start reading the plan afterwards.
  const plan = useQuery({
    queryKey: ["plan", id],
    enabled: !beforeGoal && !researching,
    queryFn: () => optionalResource(api.plan(id)),
    retry: false,
  });
  const goal = useQuery({
    queryKey: ["goal", id],
    enabled: researching || (!beforeGoal && !!plan.data),
    queryFn: () => optionalResource(api.goal(id)),
    retry: false,
  });
  const outcome = useQuery({
    queryKey: ["research-outcome", id, task.revision],
    enabled: Boolean(task.research_status) && !researching,
    queryFn: () => api.researchOutcome(id),
    retry: false,
  });

  const draft = plan.data;
  const card = goal.data;
  const matchingGoal =
    !!card &&
    !!draft &&
    card.task_id === id &&
    sameVersion(draft.goal_version, task.goal_version) &&
    sameVersion(draft.goal_version, goalReference(card));
  const editable = pendingReview && !task.package_version && matchingGoal;
  const ref = draft?.reference;
  const reviewKey = JSON.stringify([
    id,
    task.revision,
    ref?.object_id,
    ref?.version,
    ref?.content_hash,
    matchingGoal,
  ]);
  const [selection, setSelection] = useState({ key: reviewKey, ids: [] as string[] });
  // Discard the old selection during render, before any new version becomes interactive.
  if (selection.key !== reviewKey) setSelection({ key: reviewKey, ids: [] });

  const refreshTask = () => client.invalidateQueries({ queryKey: ["task", id] });
  const refresh = () =>
    Promise.all([
      refreshTask(),
      client.invalidateQueries({ queryKey: ["plan", id] }),
      client.invalidateQueries({ queryKey: ["goal", id] }),
      client.invalidateQueries({ queryKey: ["research-outcome", id] }),
    ]);
  const confirmation = useMutation({
    retry: false,
    mutationFn: (body: Schema["PlanConfirmationRequest"]) => api.confirmPlan(id, body),
    onSuccess: ({ task: updated }) => {
      client.setQueryData(["task", id], updated);
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      void client.invalidateQueries({ queryKey: ["progress", id] });
      void client.invalidateQueries({ queryKey: ["events", id] });
    },
    onError: async () => {
      setSelection({ key: reviewKey, ids: [] });
      await refresh();
    },
  });

  const busy = confirmation.isPending;
  const disabled = !editable || busy || updatingTask || plan.isFetching || goal.isFetching;
  const selected =
    editable && draft
      ? draft.candidates.filter((item) => selection.ids.includes(item.candidate_id))
      : [];
  function toggle(candidateId: string) {
    if (disabled) return;
    confirmation.reset();
    setSelection(({ ids }) => ({
      key: reviewKey,
      ids: ids.includes(candidateId)
        ? ids.filter((id) => id !== candidateId)
        : [...ids, candidateId],
    }));
  }

  function submit() {
    if (disabled || !draft || !selected.length) return;
    confirmation.mutate(
      {
        reviewed: draft.reference,
        expected_revision: task.revision,
        selected_candidate_ids: selected.map((item) => item.candidate_id),
      },
      {
        // The cache update survives navigation. Only this mounted review may redirect.
        onSuccess: (result) => navigate(taskPath(result.task)),
      },
    );
  }

  const error = confirmation.error;
  const message =
    error instanceof ApiRequestError && error.status === 409
      ? "方案或任务状态已变化。请重新审阅当前版本并勾选方案。"
      : error?.message;
  return {
    beforeGoal,
    researching,
    pendingReview,
    plan,
    outcome,
    goal,
    matchingGoal,
    reviewKey,
    refreshTask,
    refresh,
    review: { editable, disabled, busy, selected, toggle, submit, message },
  };
}

export type PlanReview = ReturnType<typeof useResearchReview>["review"];
