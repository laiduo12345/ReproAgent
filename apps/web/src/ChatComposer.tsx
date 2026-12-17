import { useEffect, useRef, type RefObject } from "react";
import { ArrowUp, FileText, Link2, Loader2, Paperclip, Square, X } from "lucide-react";
import { Button, ErrorNotice } from "./components";

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function ChatComposer({
  text,
  onTextChange,
  onSend,
  onStop,
  onCancelSubmission,
  stopping,
  stagedFiles,
  onSelectFile,
  onRemoveFile,
  onRetryFile,
  url,
  onUrlChange,
  showUrl,
  onToggleUrl,
  onImportUrl,
  busy,
  readOnly,
  placeholder,
  error,
  modelPicker,
  landing = false,
  textareaRef,
}: {
  text: string;
  onTextChange: (value: string) => void;
  onSend: () => void;
  onStop?: () => void;
  onCancelSubmission?: () => void;
  stopping?: boolean;
  stagedFiles: import("./composerDraft").Upload[];
  onSelectFile: (files: FileList | null) => void;
  onRetryFile?: (index: number) => void;
  onRemoveFile: (index: number) => void;
  url: string;
  onUrlChange: (value: string) => void;
  showUrl: boolean;
  onToggleUrl: (open: boolean) => void;
  onImportUrl: () => void;
  busy: boolean;
  readOnly: boolean;
  placeholder: string;
  error?: string;
  modelPicker?: React.ReactNode;
  landing?: boolean;
  textareaRef?: RefObject<HTMLTextAreaElement | null>;
}) {
  const internalRef = useRef<HTMLTextAreaElement>(null);
  const resolvedRef = textareaRef ?? internalRef;
  const fileInputRef = useRef<HTMLInputElement>(null);
  const urlInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const el = resolvedRef.current;
    if (!el) return;
    el.style.height = "auto";
    const maxHeight = landing ? 220 : 180;
    el.style.height = `${Math.min(el.scrollHeight, maxHeight)}px`;
  }, [text, landing, resolvedRef]);

  useEffect(() => {
    if (showUrl) {
      urlInputRef.current?.focus();
    }
  }, [showUrl]);

  const canSubmit = !busy && !readOnly && (Boolean(text.trim()) || stagedFiles.length > 0);

  return (
    <div className="relative w-full">
      {/* Floating URL Import Popover */}
      {showUrl && !readOnly && (
        <div className="mb-2.5 overflow-hidden rounded-xl border border-[#2A3348] bg-[#11151E] p-3 shadow-[0_12px_32px_rgba(0,0,0,0.5)]">
          <div className="mb-2 flex items-center justify-between gap-2">
            <label
              htmlFor="source-url"
              className="flex items-center gap-1.5 text-xs font-medium text-[#CBD5E1]"
            >
              <Link2 className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
              导入公开 GitHub Issue / 评论或 Stack Overflow 问答
            </label>
            <button
              type="button"
              onClick={() => onToggleUrl(false)}
              aria-label="关闭链接导入"
              className="rounded p-1 text-[#7C859B] transition-colors hover:bg-[#1B2232] hover:text-[#F3F4F6]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <form
            className="flex flex-wrap items-center gap-2 sm:flex-nowrap"
            onSubmit={(event) => {
              event.preventDefault();
              if (url.trim() && !busy) onImportUrl();
            }}
          >
            <input
              ref={urlInputRef}
              id="source-url"
              type="url"
              required
              value={url}
              disabled={busy}
              onChange={(event) => onUrlChange(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") onToggleUrl(false);
              }}
              placeholder="https://github.com/org/repo/issues/123"
              className="h-9 min-w-0 flex-1 rounded-lg border border-[#262E42] bg-[#0C1018] px-3 text-xs text-[#F3F4F6] placeholder:text-[#687187] focus:border-indigo-400 focus:outline-none"
            />
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={busy || !url.trim()}
            >
              {busy ? "导入中…" : "导入"}
            </Button>
          </form>
        </div>
      )}

      {/* Main ChatGPT / Claude-style Floating Composer */}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (canSubmit) onSend();
        }}
        className={`rounded-2xl border border-[#273046] bg-[#121622] transition-all focus-within:border-indigo-400/55 focus-within:shadow-[0_0_0_1px_rgba(129,140,248,0.18),0_12px_36px_rgba(0,0,0,0.45)] ${
          landing
            ? "p-3.5 shadow-[0_14px_40px_rgba(0,0,0,0.45)]"
            : "p-2.5 shadow-[0_8px_24px_rgba(0,0,0,0.3)]"
        }`}
      >
        {/* Staged Attachment Chip */}
        {stagedFiles.length > 0 && (
          <div className="mb-2 flex flex-wrap items-center gap-2 px-1">
            {stagedFiles.map(({ file: stagedFile, error: uploadError, token }, index) => <span key={stagedFile.name} className="inline-flex max-w-full items-center gap-2 rounded-lg border border-indigo-400/30 bg-indigo-500/12 px-2.5 py-1 text-xs text-indigo-100">
              <FileText
                className="h-3.5 w-3.5 shrink-0 text-indigo-300"
                aria-hidden="true"
              />
              <span className="truncate font-mono text-[11px]">
                {stagedFile.name}
              </span>
              <span className="shrink-0 text-[10px] text-indigo-200/70 tabular-nums">
                {formatFileSize(stagedFile.size)}
              </span>
              <button
                type="button"
                aria-label="移除待发送附件"
                disabled={busy}
                onClick={() => onRemoveFile(index)}
                className="rounded p-0.5 text-indigo-200/80 transition-colors hover:bg-indigo-400/20 hover:text-white"
              >
                <X className="h-3 w-3" />
              </button>
              {token && <span className="text-emerald-300">已暂存</span>}
              {uploadError && <button type="button" disabled={busy} className="text-amber-300" title={uploadError} onClick={() => onRetryFile ? onRetryFile(index) : onSend()}>重试</button>}
            </span>)}
          </div>
        )}

        <textarea
          onPaste={e => {
            if (e.clipboardData.files.length && !readOnly && !busy) {
              e.preventDefault();
              onSelectFile(e.clipboardData.files);
            }
          }}
          ref={resolvedRef}
          aria-label="补充问题"
          rows={landing ? 2 : 1}
          maxLength={50000}
          value={text}
          disabled={readOnly}
          onChange={(event) => onTextChange(event.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              if (canSubmit) onSend();
            }
          }}
          placeholder={placeholder}
          className="w-full resize-none bg-transparent px-1.5 py-1 text-[14px] leading-relaxed text-[#F3F4F6] placeholder:text-[#6E778D] focus:outline-none"
        />

        <div className="@container/composer mt-2 flex items-center justify-between gap-2 pt-1">
          <div className="flex min-w-0 items-center gap-1">
            <button
              type="button"
              disabled={busy || readOnly}
              onClick={() => fileInputRef.current?.click()}
              title="上传样本或日志附件（合计最多 16 MiB，支持拖拽）"
              className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium text-[#9CA3B4] transition-colors hover:bg-[#1A2132] hover:text-[#F3F4F6] disabled:opacity-40"
            >
              <Paperclip className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden @min-[455px]/composer:inline">添加附件</span>
            </button>
            <button
              type="button"
              disabled={busy || readOnly}
              onClick={() => onToggleUrl(!showUrl)}
              title="导入公开 GitHub Issue 或 Stack Overflow 链接"
              className={`inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium transition-colors disabled:opacity-40 ${
                showUrl
                  ? "bg-indigo-500/15 text-indigo-200"
                  : "text-[#9CA3B4] hover:bg-[#1A2132] hover:text-[#F3F4F6]"
              }`}
            >
              <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden @min-[455px]/composer:inline">导入 URL</span>
            </button>
            {modelPicker}
          </div>

          <div className="flex shrink-0 items-center gap-2.5">
            <span className="hidden text-[11px] text-[#667085] @min-[622px]/composer:inline">
              Enter 发送 · Shift+Enter 换行
            </span>
            {onCancelSubmission && (
              <button type="button" onClick={onCancelSubmission}
                className="h-8 rounded-lg px-2 text-xs text-slate-300 hover:bg-slate-800 hover:text-white">
                取消提交
              </button>
            )}
            {onStop && (
              <button type="button" onClick={onStop} disabled={stopping}
                aria-label="停止生成" title="停止生成"
                className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-600 bg-slate-800 px-2.5 text-xs text-slate-100 hover:bg-slate-700 disabled:opacity-50">
                <Square className="size-3 fill-current" aria-hidden="true" />
                <span className="hidden @min-[455px]/composer:inline">{stopping ? "正在停止" : "停止生成"}</span>
              </button>
            )}
            <button
              type="submit"
              aria-label="发送"
              disabled={!canSubmit}
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-[#4F46E5] text-white shadow-[0_1px_2px_rgba(0,0,0,0.4)] transition-colors hover:bg-[#4338CA] disabled:bg-[#1D2333] disabled:text-[#5B6478]"
            >
              {busy ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <ArrowUp className="h-4 w-4" aria-hidden="true" />
              )}
            </button>
          </div>
        </div>

        <input
          ref={fileInputRef}
          type="file" multiple
          aria-label="上传附件"
          className="sr-only"
          disabled={busy || readOnly}
          onChange={(event) => {
            onSelectFile(event.target.files);
            event.target.value = "";
          }}
        />
      </form>

      {error && (
        <div className="mt-2.5">
          <ErrorNotice message={error} />
        </div>
      )}
    </div>
  );
}
