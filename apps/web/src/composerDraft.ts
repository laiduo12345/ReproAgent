import { useEffect, useRef, useState } from "react";
import { del, get, set } from "idb-keyval";
import { api, type Submission } from "./api/client";

export type Upload = { file: File; token?: string; at?: number; error?: string };
export type Draft = {
  text: string; url?: string; files: Upload[];
  reference?: { id: string; version: number; hash: string; title: string } | null;
};
export const draftKey = (id?: string, stage = "chat") => "repro:draft:" + (id || "home") + ":" + stage;
export async function clearDraft(key: string) {
  if (typeof indexedDB !== "undefined") await del(key);
}

// Consumers are keyed by task and phase. Never overwrite text entered during hydration.
export function useDraft(key: string, value: Draft, restore: (draft: Draft) => void, pending = false) {
  const [error, warn] = useState("");
  const [loaded, ready] = useState(false);
  const initial = useRef(value);
  const latest = useRef(value);
  latest.current = value;
  useEffect(() => {
    if (typeof indexedDB === "undefined") return;
    let disposed = false;
    void get<Draft>(key).then(saved => {
      if (disposed) return;
      const d = latest.current;
      if (saved && !initial.current.text && !initial.current.files.length && !initial.current.url &&
          !d.text && !d.url && !d.files.length) restore(saved);
      ready(true);
    }).catch(() => { if (!disposed) warn("无法读取本地草稿，请检查浏览器存储权限。"); });
    return () => { disposed = true; };
  }, [key]);
  useEffect(() => {
    if (!loaded || pending) return;
    const persist = value.text || value.url || value.files.length ? set(key, value) : del(key);
    void persist.then(() => warn("")).catch(() => warn("本机未保存完整草稿，请检查存储空间。"));
  }, [loaded, pending, key, value.text, value.url, value.files, value.reference]);
  return error;
}

export function appendFiles(current: Upload[], list: FileList | null) {
  const items = [...current, ...Array.from(list || [], file => ({ file }))];
  if (items.length > 126 || items.reduce((n, i) => n + i.file.size, 0) > 16 * 1024 * 1024)
    throw Error("附件不能超过 16 MiB。");
  if (new Set(items.map(i => i.file.name)).size !== items.length)
    throw Error("附件重名，请修改文件名后添加。");
  return items;
}

export async function prepareUploads(task: string, items: Upload[], update: (items: Upload[]) => void, input: Submission) {
  if (!items.length) return [];
  const next = [...items];
  for (let i = 0; i < items.length; i++) {
    if (input.signal.aborted) throw Error("已取消提交");
    const item = items[i];
    if (item.token && item.at && Date.now() - item.at < 23 * 3600_000) continue;
    try {
      const { upload_id } = await api.stageFile(task, item.file, input);
      next[i] = { file: item.file, token: upload_id, at: Date.now() };
    } catch (err) {
      next[i] = { file: item.file, error: (err as Error).message };
    }
    update([...next]);
  }
  if (next.some(item => !item.token)) throw Error("部分附件上传失败。请重试或移除失败项。");
  return next.map(item => item.token!);
}
