import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { ApiRequestError } from "./api/client";
import { settings, type Defaults } from "./api/model-settings";
import { Button, ErrorNotice, Panel, Skeleton } from "./components";
import { DiskPolicy, ResourceFields, readResources } from "./ResourceFields";
import { BudgetFields, readBudget } from "./BudgetFields";

const queryKey = ["settings", "defaults"];

export function BudgetPanel() {
  const [written, setWritten] = useState<number | null>(null);
  const query = useQuery({
    queryKey, queryFn: ({ signal }) => settings.defaults(signal), retry: false,
    refetchOnWindowFocus: false,
  });
  return (
    <Panel title="新任务默认配额" subtitle="建单时生效，已有任务保持原值" icon={<Gauge className="size-4" />} accentBar>
      {query.isError ? <ErrorNotice message="未能读取默认配额。" retry={() => void query.refetch()} />
        : query.data ? <BudgetForm key={query.data.revision} saved={query.data} written={written} onSave={setWritten} /> : <Skeleton />}
    </Panel>
  );
}

function BudgetForm({ saved, written, onSave }: {
  saved: Defaults; written: number | null; onSave: (revision: number) => void;
}) {
  const client = useQueryClient();
  const [error, setError] = useState<{ section: "budget" | "resources"; message: string }>();
  const [dirty, setDirty] = useState(false);
  const save = useMutation({
    mutationFn: ({budget, resources}: Pick<Defaults, "budget" | "resources">) =>
      settings.saveDefaults(saved.revision, budget, resources),
    retry: false,
    onSuccess: (response) => {
      onSave(response.revision);
      client.setQueryData(queryKey, response);
      return client.invalidateQueries({ queryKey });
    },
  });
  const conflict = save.error instanceof ApiRequestError && save.error.status === 409;
  const capacity = save.error instanceof ApiRequestError && save.error.detail?.code === "host_capacity"
    ? save.error.message : undefined;

  function submit(form: FormData) {
    let resources;
    try {
      resources = readResources(form);
    } catch (error) {
      setError({ section: "resources", message: (error as Error).message });
      return;
    }
    try {
      save.mutate({ budget: readBudget(form, saved.budget), resources });
    } catch (error) {
      setError({ section: "budget", message: (error as Error).message });
    }
  }
  return (
    <form className="space-y-4 text-xs" onSubmit={(event) => {
      event.preventDefault();
      if (!save.isPending && !conflict) submit(new FormData(event.currentTarget));
    }} onChange={() => { setDirty(true); setError(undefined); if (save.isError && !conflict) save.reset(); }}>
      <fieldset disabled={save.isPending || conflict} className="min-w-0 space-y-3 border-b border-border pb-4">
        <legend className="font-medium text-ink">任务资源</legend>
        <ResourceFields limits={saved.resources} />
        <p className="leading-5 text-ink-secondary">方案审阅时可单独调整。磁盘包含任务文件和容器写入。<DiskPolicy /></p>
        {error?.section === "resources" && <ErrorNotice message={error.message} />}
        {capacity && <ErrorNotice message={capacity} />}
      </fieldset>
      <h3 className="font-medium text-ink">运行预算</h3>
      <fieldset disabled={save.isPending || conflict} className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-4">
        <BudgetFields limits={saved.budget} />
      </fieldset>
      {error?.section === "budget" && <ErrorNotice message={error.message} />}
      {save.isError && !capacity &&
        <ErrorNotice message={conflict ? "配额已变化，请重新读取后核对。" : save.error.message || "保存失败，请稍后重试。"}
        retry={conflict ? () => void client.invalidateQueries({ queryKey }) : undefined} />}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
        <p className="text-ink-secondary">费用留空表示未设上限，填 0 表示无费用额度。</p>
        <div className="flex items-center gap-3">
          {!dirty && saved.revision === written && <span role="status" className="text-emerald-300">已保存</span>}
          <Button variant="primary" type="submit" size="sm" disabled={save.isPending || conflict || !dirty}>
            {save.isPending ? "保存中…" : "保存默认配额"}
          </Button>
        </div>
      </div>
    </form>
  );
}
