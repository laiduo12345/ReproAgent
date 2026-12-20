import { createPortal } from "react-dom";
import { useId, useLayoutEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";

export function Dialog({
  title, onDismiss, children,
}: { title: string; onDismiss: () => void; children: ReactNode }) {
  const labelledBy = useId();
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  // A menu can hide its trigger while the modal is open.
  return createPortal(
    <dialog
      ref={ref}
      aria-labelledby={labelledBy}
      className="m-auto max-h-[90dvh] w-[min(32rem,92vw)] overflow-y-auto rounded-2xl border border-border-strong bg-surface text-ink shadow-2xl backdrop:bg-black/70 backdrop:backdrop-blur-sm"
      onCancel={(event) => { event.preventDefault(); onDismiss(); }}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          onDismiss();
        }
      }}
      onClick={(event) => {
        event.stopPropagation();
        if (event.target === event.currentTarget) onDismiss();
      }}
    >
      <div className="space-y-4 p-5 text-[13px] leading-relaxed">
        <header className="flex items-center justify-between gap-3">
          <h2 id={labelledBy} className="text-base font-semibold">{title}</h2>
          <button type="button" onClick={onDismiss} aria-label="关闭"
            className="rounded-lg p-1.5 text-ink-secondary hover:bg-hover hover:text-ink">
            <X className="size-4" aria-hidden="true" />
          </button>
        </header>
        {children}
      </div>
    </dialog>, document.body,
  );
}
