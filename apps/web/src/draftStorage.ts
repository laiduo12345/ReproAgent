import { del } from "idb-keyval";
import { localKey } from "./api/session";

export const draftKey = (id?: string, stage = "chat") => localKey("repro:draft:" + (id || "home") + ":" + stage);
export async function clearDraft(key: string) {
  if (typeof indexedDB !== "undefined") await del(key);
}
