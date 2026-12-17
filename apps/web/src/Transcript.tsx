import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowDown } from "lucide-react";

export function Transcript({ children, className = "" }: { children: ReactNode; className?: string }) {
  const panel = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const [away, setAway] = useState(false);
  function bottom() {
    const el = panel.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  }
  useLayoutEffect(bottom);
  useLayoutEffect(() => {
    const el = panel.current!;
    if (typeof ResizeObserver === "undefined") return;
    const changes = new ResizeObserver(bottom);
    changes.observe(el);
    changes.observe(el.firstElementChild!);
    return () => changes.disconnect();
  }, []);
  return <div className="relative flex min-h-0 flex-1 flex-col">
    <div ref={panel} data-transcript="" className={"min-h-0 flex-1 overflow-y-auto overscroll-contain " + className}
      onScroll={({ currentTarget: el }) => {
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 32;
        setAway(!follow.current);
      }}>
      <div>{children}</div>
    </div>
    {away && <button type="button" className="absolute bottom-3 left-1/2 inline-flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-indigo-300/25 bg-[#202840] px-3 py-2 text-xs text-indigo-100 shadow-lg hover:bg-indigo-900"
      onClick={() => { follow.current = true; setAway(false); bottom(); }}>
      <ArrowDown size={14}/>回到底部</button>}
  </div>;
}
