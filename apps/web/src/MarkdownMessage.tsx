import { copyText } from "./lan";
import { memo, useEffect, useState, type ComponentPropsWithoutRef } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remend from "remend";
import { Check, Copy } from "lucide-react";
import "./markdown.css";

const highlight = () => import("./highlight");
const Code = memo(function Code({ children, className }: ComponentPropsWithoutRef<"code">) {
  const code = String(children ?? "");
  const language = className?.match(/language-([^ ]+)/)?.[1];
  const [color, setColor] = useState<{ source: string; html: string }>();
  useEffect(() => {
    if (!language || code.length > 50000) return;
    let alive = true;
    const timer = setTimeout(() => {
      void highlight().then(({ paint }) => {
        const html = paint(code, language);
        if (alive && html) setColor({ source: code, html });
      }).catch(() => {}); // Offline chunks and unknown languages keep the original text.
    }, 90);
    return () => { alive = false; clearTimeout(timer); };
  }, [code, language]);
  // Only the escaped output of our local highlighter can reach this sink.
  return language && color?.source === code
    ? <code className={className} dangerouslySetInnerHTML={{ __html: color.html }} />
    : <code className={className}>{code}</code>;
});

const renderers: Components = {
  code: ({ children, className }) => <Code className={className}>{children}</Code>,
  pre: function Block({ node, children }) {
    const first = node?.children[0];
    const lang = first?.type === "element" && String(first.properties.className || "").match(/language-(\S+)/)?.[1];
    const [copied, setCopied] = useState(false);
    return <section className="my-3 overflow-hidden rounded-xl border border-border bg-[#0b101a]">
      <div className="flex justify-between gap-3 bg-[#171d2b] px-3 py-1.5 text-xs text-ink-secondary">
        <span className="truncate">{lang || "text"}</span>
        <button className="inline-flex items-center gap-1 hover:text-white" type="button" onClick={async e => {
          const raw = e.currentTarget.parentElement?.nextElementSibling?.textContent ?? "";
          try {
            await copyText(raw.replace(/\n$/, ""));
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
          } catch { setCopied(false); }
        }}>{copied ? <Check size={13}/> : <Copy size={13}/>}{copied ? "已复制" : "复制"}</button>
      </div>
      <pre>{children}</pre>
    </section>;
  },
  table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
  a: ({ href, children }) => href && /^https?:\/\//i.test(href)
    ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
  // Do not send client requests to arbitrary image tracking URLs.
  img: ({ src, alt }) => typeof src === "string" && /^https?:\/\//i.test(src)
    ? <a href={src} target="_blank" rel="noopener noreferrer">{alt || "查看图片"}</a> : <span>{alt}</span>,
};
const plugins = [remarkGfm];
export const MarkdownMessage = memo(function MarkdownMessage({ text, streaming = false }: { text: string; streaming?: boolean }) {
  return <div className="reply-md"><Markdown skipHtml components={renderers} remarkPlugins={plugins}>
    {streaming ? remend(text) : text}
  </Markdown></div>;
});
