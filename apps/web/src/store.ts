import { create } from "zustand";
import type { TaskStatus } from "./api/contracts";

export const useWorkspace = create<{
  search: string;
  status: TaskStatus | "";
  sidebarOpen: boolean;
  goalPanelOpen: boolean;
  setSearch: (search: string) => void;
  setStatus: (status: TaskStatus | "") => void;
  setSidebarOpen: (open: boolean) => void;
  toggleSidebar: () => void;
  setGoalPanelOpen: (open: boolean) => void;
  toggleGoalPanel: () => void;
}>((set) => ({
  search: "",
  status: "",
  sidebarOpen: true,
  goalPanelOpen: true,
  setSearch: (search) => set({ search }),
  setStatus: (status) => set({ status }),
  setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
  toggleSidebar: () => set((state) => ({ sidebarOpen: !state.sidebarOpen })),
  setGoalPanelOpen: (goalPanelOpen) => set({ goalPanelOpen }),
  toggleGoalPanel: () => set((state) => ({ goalPanelOpen: !state.goalPanelOpen })),
}));
