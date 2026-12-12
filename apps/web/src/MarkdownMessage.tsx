import { useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";

type Block =
  | { kind: "code"; lang: string; code: string }
  | { kind: "text"; content: string };

function splitCodeBlocks(text: string): Block[] {
  const blocks: Block[] = [];
  const pattern = /```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      blocks.push({ kind: "text", content: text.slice(lastIndex, match.index) });
    }
    blocks.push({
      kind: "code",
      lang: match[1] || "text",
      code: match[2].replace(/\n$/, ""),
    });
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < text.length) {
    blocks.push({ kind: "text", content: text.slice(lastIndex) });
  }
  return blocks;
}

function renderInline(line: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const tokenPattern = /(`[^`]+`|\*\*[^*]+\*\*|https?:\/\/[^\s)<>]+)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let idx = 0;

  while ((match = tokenPattern.exec(line)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(line.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("`") && token.endsWith("`")) {
      nodes.push(
        <code
          key={`${keyPrefix}-c-${idx++}`}
          className="rounded bg-[#1B2232] px-1.5 py-0.5 font-mono text-[0.88em] text-indigo-200"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("**") && token.endsWith("**")) {
      nodes.push(
        <strong
          key={`${keyPrefix}-b-${idx++}`}
          className="font-semibold text-[#F3F4F6]"
        >
          {token.slice(2, -2)}
        </strong>,
      );
    } else {
      nodes.push(
        <a
          key={`${keyPrefix}-a-${idx++}`}
          href={token}
          target="_blank"
          rel="noreferrer"
          className="break-all text-indigo-300 underline decoration-indigo-400/40 underline-offset-2 transition-colors hover:text-indigo-200"
        >
          {token}
        </a>,
      );
    }
    lastIndex = tokenPattern.lastIndex;
  }

  if (lastIndex < line.length) {
    nodes.push(line.slice(lastIndex));
  }
  return nodes;
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(code);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="my-2.5 overflow-hidden rounded-xl border border-[#1F2636] bg-[#080A0F]">
      <div className="flex items-center justify-between border-b border-[#181E2B] bg-[#0D1119] px-3 py-1.5 text-[11px] text-[#7C859B]">
        <span className="font-mono">{lang}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-[#9CA3B4] transition-colors hover:bg-[#181F2E] hover:text-[#F3F4F6]"
        >
          {copied ? (
            <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
          ) : (
            <Copy className="h-3 w-3" aria-hidden="true" />
          )}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      <pre className="overflow-x-auto px-3.5 py-3 font-mono text-[12.5px] leading-relaxed text-[#D8E1F0]">
        <code>{code}</code>
      </pre>
    </div>
  );
}

function renderTextBlock(content: string, blockKey: string): ReactNode {
  const lines = content.split("\n");
  const elements: ReactNode[] = [];
  let listItems: string[] = [];
  let listOrdered = false;
  let paragraphLines: string[] = [];
  let partIdx = 0;

  const flushParagraph = () => {
    if (!paragraphLines.length) return;
    const text = paragraphLines.join("\n");
    elements.push(
      <p
        key={`${blockKey}-p-${partIdx++}`}
        className="whitespace-pre-wrap leading-[1.7]"
      >
        {renderInline(text, `${blockKey}-p-${partIdx}`)}
      </p>,
    );
    paragraphLines = [];
  };

  const flushList = () => {
    if (!listItems.length) return;
    const Tag = listOrdered ? "ol" : "ul";
    elements.push(
      <Tag
        key={`${blockKey}-l-${partIdx++}`}
        className={`space-y-1 pl-5 leading-[1.65] ${listOrdered ? "list-decimal" : "list-disc"}`}
      >
        {listItems.map((item, idx) => (
          <li key={idx}>{renderInline(item, `${blockKey}-li-${partIdx}-${idx}`)}</li>
        ))}
      </Tag>,
    );
    listItems = [];
  };

  for (const rawLine of lines) {
    const bulletMatch = rawLine.match(/^\s*[-*]\s+(.+)$/);
    const orderedMatch = rawLine.match(/^\s*\d+\.\s+(.+)$/);

    if (bulletMatch) {
      flushParagraph();
      if (listItems.length && listOrdered) flushList();
      listOrdered = false;
      listItems.push(bulletMatch[1]);
      continue;
    }
    if (orderedMatch) {
      flushParagraph();
      if (listItems.length && !listOrdered) flushList();
      listOrdered = true;
      listItems.push(orderedMatch[1]);
      continue;
    }
    if (rawLine.trim() === "") {
      flushList();
      flushParagraph();
      continue;
    }
    flushList();
    paragraphLines.push(rawLine);
  }

  flushList();
  flushParagraph();

  return <div key={blockKey} className="space-y-2.5">{elements}</div>;
}

export function MarkdownMessage({ text }: { text: string }) {
  const blocks = splitCodeBlocks(text);
  return (
    <div className="space-y-2 text-[14px] text-[#E2E8F4]">
      {blocks.map((block, index) =>
        block.kind === "code" ? (
          <CodeBlock key={`code-${index}`} lang={block.lang} code={block.code} />
        ) : (
          renderTextBlock(block.content, `txt-${index}`)
        ),
      )}
    </div>
  );
}
