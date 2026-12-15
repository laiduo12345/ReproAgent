import { useRef, useState } from "react";
import { Plus, X } from "lucide-react";
import { ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { BudgetFields, readBudget } from "./BudgetFields";
import { Button, ErrorNotice } from "./components";
import { Dialog } from "./Dialog";

type Card = Schema["GoalCardVersion"];
type Update = Schema["GoalUpdateRequest"];
const core = { goal: "目标", observed_behavior: "问题现象", expected_behavior: "预期行为" };
const lists = { reproduction_steps: "复现步骤", constraints: "约束条件", acceptance_criteria: "验收条件" };
const area = "settings-input h-auto min-h-14 py-2 leading-5";

function FactList({ name, label, initial }: {
  name: keyof typeof lists | "environment";
  label: string;
  initial: (Schema["GoalFact"] & { name?: string })[];
}) {
  const [rows, setRows] = useState(() => initial.map((_, index) => index));
  const next = useRef(rows.length);
  return (
    <section className="space-y-1">
      <div className="flex items-center justify-between">
        <h3 className="font-medium">{label}</h3>
        <Button size="sm" variant="ghost" aria-label={"添加" + label}
          onClick={() => setRows([...rows, next.current++])}>
          <Plus className="size-3.5" />添加
        </Button>
      </div>
      {rows.map((id, index) => (
        <div className="flex items-start gap-2" key={id}>
          {name === "environment" &&
            <input name="environment_name" aria-label={"环境名称 " + (index + 1)} maxLength={50000}
              defaultValue={initial[id]?.name}
              placeholder="名称" className="settings-input w-1/3" />}
          <textarea name={name} aria-label={label + " " + (index + 1)} maxLength={50000}
            className={name === "environment" ? "settings-input flex-1 py-2" : area + " flex-1"}
            rows={name === "environment" ? 1 : 2} placeholder="待澄清"
            defaultValue={initial[id]?.value ?? ""} />
          <Button size="sm" variant="ghost" className="mt-2" aria-label={"移除" + label + " " + (index + 1)}
            disabled={name === "acceptance_criteria" && rows.length === 1}
            onClick={() => setRows(rows.filter(key => key !== id))}>
            <X className="size-3.5" />
          </Button>
        </div>
      ))}
    </section>
  );
}

// Omit untouched fields. Explicitly sending acceptance_criteria breaks its link to expected_behavior.
function changes(form: FormData, card: Card, revision: number, locked: boolean) {
  const update: Update = { expected_revision: revision };
  const text = (name: string) => String(form.get(name) ?? "").trim();
  const values = (name: string) => form.getAll(name).map(v => String(v).trim() || null);
  for (const key of Object.keys(core) as (keyof typeof core)[]) {
    const value = text(key);
    if (value === (card[key].value ?? "")) continue;
    if (!value) throw new Error(core[key] + "不能清空。");
    update[key] = value;
  }
  const names = values("environment_name");
  if (names.some(name => !name) || new Set(names).size !== names.length)
    throw new Error("环境名称不能为空或重复。");
  const environment = values("environment").map((value, i) => ({ name: names[i]!, value }));
  if (environment.length !== card.environment.length ||
      environment.some(({ name, value }, i) => card.environment[i].name !== name || card.environment[i].value !== value))
    update.environment = environment;
  for (const key of Object.keys(lists) as (keyof typeof lists)[]) {
    if (key === "acceptance_criteria" && !form.has(key)) continue;
    const entries = values(key);
    if ((key === "acceptance_criteria" && !card.independent_acceptance) ||
        entries.length !== card[key].length || entries.some((value, i) => value !== card[key][i].value))
      update[key] = entries;
  }
  const specified = text("mode") === "specified";
  const method = text("specified_solution");
  if (specified && !method) throw new Error("指定方案必须填写核心方法。");
  if (text("mode") !== card.research_mode || (specified && method !== card.specified_solution)) {
    update.research_mode = specified ? "specified" : "auto_discover";
    if (specified) update.specified_solution = method;
  }
  if (!locked) {
    const budget = readBudget(form, card.budget);
    if ((Object.keys(budget) as (keyof typeof budget)[]).some(k => (budget[k] ?? null) !== (card.budget[k] ?? null)))
      update.budget = budget;
  }
  if (Object.keys(update).length === 1) throw new Error("尚未修改目标草稿。");
  return update;
}

export default function GoalEditor({ base, card, task, onSave, onClose, refreshing }: {
  base: { card: Card; revision: number; locked: boolean };
  card: Card;
  task: Schema["TaskDetail"];
  onSave: (body: Update) => Promise<void>;
  onClose: () => void;
  refreshing: boolean;
}) {
  // Keep the revision that was actually opened, even if SSE replaces the cache mid-edit.
  const original = base.card;
  const [mode, setMode] = useState(original.research_mode);
  const [independent, setIndependent] = useState(!!original.independent_acceptance);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const stale = conflict || task.revision !== base.revision || card.content_hash !== original.content_hash ||
    card.version !== original.version || card.goal_id !== original.goal_id;
  async function save(form: FormData) {
    if (saving || stale || refreshing) return;
    setSaving(true);
    setError("");
    try {
      await onSave(changes(form, original, base.revision, base.locked));
      onClose();
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 409) setConflict(true);
      else setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }
  return (
    <Dialog title={"编辑目标草稿 · v" + original.version} onDismiss={() => { if (!saving) onClose(); }}>
      <form className="flex max-h-[calc(90dvh-5.5rem)] flex-col text-xs" onSubmit={e => {
        e.preventDefault();
        void save(new FormData(e.currentTarget));
      }}>
        <div className="min-h-0 overflow-y-auto overscroll-contain scroll-py-8 px-1 pb-4">
          <fieldset className="min-w-0 space-y-3" disabled={saving || stale}>
            {(Object.keys(core) as (keyof typeof core)[]).map(key =>
              <label className="block" key={key}>{core[key]}
                <textarea name={key} rows={2} maxLength={50000} defaultValue={original[key].value ?? ""} className={area} />
              </label>)}
            <div className="border-t border-border pt-3 text-ink-secondary">
              环境值及列表内容留空表示未知。移除一行可删除该项。
            </div>
            <FactList name="environment" label="运行环境" initial={original.environment} />
            <FactList name="reproduction_steps" label={lists.reproduction_steps} initial={original.reproduction_steps} />
            <FactList name="constraints" label={lists.constraints} initial={original.constraints} />
            <label className="flex items-center gap-2 border-t border-border pt-3">
              <input type="checkbox" checked={independent} disabled={original.independent_acceptance}
                onChange={e => setIndependent(e.target.checked)} />独立设置验收条件
            </label>
            {independent
              ? <FactList name="acceptance_criteria" label={lists.acceptance_criteria} initial={original.acceptance_criteria} />
              : <p className="text-ink-secondary">验收条件跟随预期行为。独立设置并保存后，两者可分别修改。</p>}
            <fieldset className="flex flex-wrap gap-4">
              <legend className="mb-2 font-medium">研究模式</legend>
              <label><input type="radio" name="mode" value="auto_discover" checked={mode === "auto_discover"}
                onChange={() => setMode("auto_discover")} /> 自动研究</label>
              <label><input type="radio" name="mode" value="specified" checked={mode === "specified"}
                onChange={() => setMode("specified")} /> 验证指定方案</label>
            </fieldset>
            {mode === "specified" && <label className="block">核心方法
              <textarea className={area} name="specified_solution" maxLength={50000}
                defaultValue={original.specified_solution ?? ""} rows={2} />
            </label>}
            <h3 className="border-t border-border pt-3 font-medium">任务预算</h3>
            {base.locked ? <p className="text-ink-secondary">沿用已授权的任务预算。额度耗尽后请在人工审批中追加。</p> : <>
              <div className="grid grid-cols-2 gap-3"><BudgetFields limits={original.budget} /></div>
              <p className="text-ink-secondary">费用留空表示未设上限，填 0 表示无费用额度。</p>
            </>}
          </fieldset>
        </div>
        <div className="shrink-0 space-y-2 border-t border-border pt-3">
          {stale && !saving && <ErrorNotice message="目标或任务状态已变化，请关闭编辑并重新审阅最新版本。" />}
          {error && <ErrorNotice message={error} />}
          <div className="flex justify-end gap-2">
            <Button size="sm" disabled={saving} onClick={onClose}>取消编辑</Button>
            <Button size="sm" type="submit" variant="primary" disabled={saving || stale || refreshing}>
              {saving ? "保存中…" : "保存草稿"}
            </Button>
          </div>
        </div>
      </form>
    </Dialog>
  );
}
