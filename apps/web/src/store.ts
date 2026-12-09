import { create } from "zustand";
import type { TaskStatus } from "./api/contracts";
export const useWorkspace = create<{
  search: string;
  status: TaskStatus | "";
  setSearch: (search: string) => void;
  setStatus: (status: TaskStatus | "") => void;
}>((set) => ({
  search: "",
  status: "",
  setSearch: (search) => set({ search }),
  setStatus: (status) => set({ status }),
}));
