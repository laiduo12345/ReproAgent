import { useTaskEvents } from "./TaskEventProvider";
import { useResearchFeedback } from "./useResearchFeedback";
import { useEffect, useRef, useState } from "react";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { taskPath } from "./api/task-navigation";

function sameVersion(a: Schema["VersionRef"], b?: Schema["VersionRef"] | null) {
  return (
    a.object_id === b?.object_id && a.version === b.version && a.content_hash === b.content_hash
  );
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
  const priorPackage = pendingReview ? task.package_version : null;
  const updatingTask = useIsFetching({ queryKey: ["task", id], exact: true }) > 0;

  const wasResearching = useRef(researching);
  useEffect(() => {
    if (wasResearching.current && !researching) {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
    }
    wasResearching.current = researching;
  }, [client, researching]);

  // An approval response can refresh the task before the publication event arrives.
  // Never reuse the frozen draft cached before the decision.
  const plan = useQuery({
    queryKey: priorPackage ? ["plan", id, task.revision] : ["plan", id],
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
  const ref = draft?.reference;
  const { events, loading } = useTaskEvents();
  const published = events.filter((event) => event.type === "plan.updated").at(-1)?.payload.version;
  // Drafts and their packages share the same ID and version, but have different hashes.
  const newerDraft = !!priorPackage && ref?.object_id === priorPackage.object_id &&
    ref.version > priorPackage.version;
  // Approvals recorded before plan.updated was emitted can still be awaiting review.
  // Only consult history for a missing publication, never to override a conflicting new one.
  const needsHistory = newerDraft && !loading && (!published ||
    (published.object_id === priorPackage.object_id && published.version <= priorPackage.version));
  const history = useQuery({
    queryKey: ["research-versions", id, task.revision],
    enabled: needsHistory,
    queryFn: () => api.researchVersions(id),
    retry: false,
  });
  const matchesEvent = !!published && sameVersion(published, ref);
  const matchesHistory = needsHistory && history.isSuccess && history.data.revision === task.revision &&
    history.data.drafts.some(item => item.confirmable && sameVersion(item.draft.reference, ref));
  const matchingPlan = priorPackage
    ? newerDraft && (matchesEvent || matchesHistory)
    : !published || matchesEvent;
  const editable = pendingReview && matchingGoal && matchingPlan;
  const reviewKey = JSON.stringify([
    id,
    task.revision,
    task.goal_version,
    task.waiting_reason,
    !draft && outcome.data?.job_id,
    ref?.object_id,
    ref?.version,
    ref?.content_hash,
    matchingGoal,
    matchingPlan,
  ]);
  const [selection, setSelection] = useState({ key: reviewKey, ids: [] as string[] });
  // Discard the old selection during render, before any new version becomes interactive.
  if (selection.key !== reviewKey) setSelection({ key: reviewKey, ids: [] });
  const clearSelection = () => setSelection({ key: reviewKey, ids: [] });
  const feedback = useResearchFeedback(task, reviewKey, clearSelection);

  const refreshTask = () => client.invalidateQueries({ queryKey: ["task", id] });
  const refresh = () =>
    Promise.all([
      refreshTask(),
      client.invalidateQueries({ queryKey: ["plan", id] }),
      client.invalidateQueries({ queryKey: ["goal", id] }),
      client.invalidateQueries({ queryKey: ["research-outcome", id] }),
      client.invalidateQueries({ queryKey: ["research-versions", id] }),
    ]);
  const confirmation = useMutation({
    retry: false,
    mutationFn: (body: Schema["PlanConfirmationRequest"]) => api.confirmPlan(id, body),
    onSuccess: ({ task: updated }) => {
      client.setQueryData<Schema["TaskDetail"]>(["task", id], previous =>
        previous && previous.revision > updated.revision ? previous : updated);
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      void client.invalidateQueries({ queryKey: ["progress", id] });
    },
    onError: async () => {
      setSelection({ key: reviewKey, ids: [] });
      await refresh();
    },
  });

  const busy = confirmation.isPending;
  const feedbackDisabled = busy || feedback.busy || updatingTask || plan.isFetching || goal.isFetching ||
    (needsHistory && history.isFetching);
  const disabled = !editable || feedbackDisabled || !!feedback.form;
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
    matchingPlan,
    checkingPlan: newerDraft && !matchesEvent && (loading || (needsHistory && history.isPending)),
    historyError: needsHistory ? history.error : null,
    reviewKey,
    feedback,
    feedbackDisabled,
    refreshTask,
    refresh,
    review: { editable, disabled, busy, selected, toggle, submit, message, supplement: feedback.open },
  };
}

export type PlanReview = ReturnType<typeof useResearchReview>["review"];
