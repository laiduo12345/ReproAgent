import { useTaskEvents } from "./TaskEventProvider";
import { useResearchFeedback } from "./useResearchFeedback";
import { useEffect, useRef, useState } from "react";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { sameVersion } from "./api/report";
import { taskPath } from "./api/task-navigation";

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

  // A feedback or approval receipt can precede the publication event.
  // Never reuse the plan from an earlier task revision.
  const plan = useQuery({
    queryKey: ["plan", id, task.revision],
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
  // REST can win the race with publication. A later or conflicting publication
  // takes precedence over the cache, even if history still lists the old draft.
  const matchesEvent = !!published && sameVersion(published, ref);
  const absentOrOlder = !published || (!!ref && published.object_id === ref.object_id &&
    published.version < ref.version);
  const needsHistory = pendingReview && !!ref && absentOrOlder;
  const history = useQuery({
    queryKey: ["research-versions", id, task.revision],
    refetchInterval: researching ? 2500 : false,
    enabled: researching || !!task.package_version || needsHistory || (pendingReview && (ref?.version ?? 0) > 1),
    queryFn: () => api.researchVersions(id),
    retry: false,
  });
  const versions = history.isSuccess && history.data.revision === task.revision ? history.data : null;
  const matchesHistory = needsHistory && versions?.drafts.some(item => item.confirmable &&
    sameVersion(item.draft.reference, ref) && sameVersion(item.draft.goal_version, task.goal_version));
  const matchingPlan = !pendingReview || ((!priorPackage || newerDraft) &&
    (matchesEvent || !!matchesHistory));
  const checkingPlan = pendingReview && (loading || (needsHistory && history.isPending));
  const editable = pendingReview && matchingGoal && matchingPlan && !checkingPlan;
  const frozen = task.package_version;
  const record = frozen && versions?.packages.find(({ package: pkg }) =>
    pkg.task_id === id && pkg.package_id === frozen.object_id && pkg.version === frozen.version &&
    pkg.content_hash === frozen.content_hash);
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
  // Carry a selection through our own resource-only revision, never through another edit.
  const [transfer, setTransfer] = useState<{hash:string; revision:number; ids:string[]}>();
  const appliedHere = transfer?.hash === ref?.content_hash && transfer?.revision === task.revision;
  if (editable && appliedHere && transfer) {
    setSelection({key:reviewKey, ids:transfer.ids});
    setTransfer(undefined);
  } else if (selection.key !== reviewKey) setSelection({ key: reviewKey, ids: [] });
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
    networkMode: "always",
    mutationFn: (body: Schema["PlanConfirmationRequest"]) => api.confirmPlan(id, body),
    onSuccess: ({ task: updated }) => {
      client.setQueryData<Schema["TaskDetail"]>(["task", id], previous =>
        updated.id !== id || (previous && previous.revision > updated.revision) ? previous : updated);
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
  const taskReadFailed = client.getQueryState(["task", id])?.status === "error";
  const feedbackDisabled = busy || feedback.busy || updatingTask || taskReadFailed || plan.isFetching || goal.isFetching ||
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
        onSuccess: ({ task: result }) => {
          const latest = client.getQueryData<Schema["TaskDetail"]>(["task", id]);
          if (result.id === id && latest?.revision === result.revision) navigate(taskPath(result));
        },
      },
    );
  }

  const error = confirmation.error;
  const message =
    error instanceof ApiRequestError && error.status === 409
      ? "方案或任务状态已变化。请重新审阅当前版本并勾选方案。"
      : error?.message;
  return {
    versions,
    beforeGoal,
    researching,
    pendingReview,
    plan,
    outcome,
    goal,
    matchingGoal,
    matchingPlan,
    checkingPlan,
    record,
    readingRecord: !!frozen && history.isPending,
    historyError: needsHistory ? history.error : null,
    reviewKey,
    feedback,
    feedbackDisabled,
    taskReadFailed,
    refreshTask,
    refresh,
    review: { editable, disabled, busy, selected, toggle, submit, message, supplement: feedback.open, feedbackDisabled,
      id, revision:task.revision,
      appliedResources: (updated:Schema["TaskResources"]) => {
        if (updated.reviewed) setTransfer({hash:updated.reviewed.content_hash, revision:updated.revision,
          ids:selected.map(c=>c.candidate_id)});
      },
    },
  };
}

export type PlanReview = ReturnType<typeof useResearchReview>["review"];
