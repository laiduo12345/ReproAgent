import { del } from "idb-keyval";

export const draftKey = (id?: string, stage = "chat") => "repro:draft:" + (id || "home") + ":" + stage;
export async function clearDraft(key: string) {
  if (typeof indexedDB !== "undefined") await del(key);
}
