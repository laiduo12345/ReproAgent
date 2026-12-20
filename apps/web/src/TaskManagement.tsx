import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";
import type { Schema } from "./api/contracts";
import { ConsentHistory } from "./OutboundConsent";
import { pendingControl, TaskControls } from "./TaskControls";

const TaskBudget = lazy(() => import("./TaskBudget").then(module => ({ default: module.TaskBudget })));

export function TaskManagement({ task }: { task: Schema["TaskDetail"] }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const pending = pendingControl(task);
  function close() {
    setOpen(false);
    trigger.current?.focus();
  }
  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    function outside(event: Event) {
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !trigger.current?.contains(target)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open]);
  return <>
    {pending && <TaskControls task={task} />}
    <div className="relative">
      <button type="button" ref={trigger} aria-label="任务管理" aria-expanded={open} aria-haspopup="menu"
        className="inline-flex h-8 items-center gap-1 rounded-lg px-2 text-xs font-medium text-ink-secondary hover:bg-hover hover:text-ink aria-expanded:bg-elevated aria-expanded:text-ink"
        onClick={() => setOpen(!open)}
        onKeyDown={event => {
          if (event.key === "ArrowDown") { event.preventDefault(); setOpen(true); }
        }}>
        任务管理 <ChevronDown className="size-3.5" aria-hidden />
      </button>
      <div ref={menu} role="menu" aria-label="任务管理" hidden={!open} onClick={close}
        className="absolute top-full right-0 mt-1 w-40 space-y-0.5 rounded-xl border border-border-strong bg-elevated p-1.5 shadow-xl [&>button]:w-full [&>button]:justify-start [&>button:focus]:bg-hover"
        onKeyDown={event => {
          if (!open) return;
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            close();
          }
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const items = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]')];
            const index = items.indexOf(document.activeElement as HTMLElement);
            items[(index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
          }
        }}>
        <Suspense fallback={null}><TaskBudget task={task} /></Suspense>
        <ConsentHistory taskId={task.id} />
        {!pending && <TaskControls task={task} />}
      </div>
    </div>
  </>;
}
