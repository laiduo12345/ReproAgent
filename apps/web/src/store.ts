import { create } from "zustand";
import type { TaskStatus } from "./api/contracts";

export const useWorkspace = create<{
  search: string;
  status: TaskStatus | "";
  sidebarOpen: boolean;
  goalPanelOpen: boolean;
  planPanelOpen: boolean;
  setPlanPanelOpen: (open: boolean) => void;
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
  planPanelOpen: true,
  setPlanPanelOpen: (planPanelOpen) => set({ planPanelOpen }),
  setSearch: (search) => set({ search }),
  setStatus: (status) => set({ status }),
  setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
  toggleSidebar: () => set((state) => ({ sidebarOpen: !state.sidebarOpen })),
  setGoalPanelOpen: (goalPanelOpen) => set({ goalPanelOpen }),
  toggleGoalPanel: () => set((state) => ({ goalPanelOpen: !state.goalPanelOpen })),
}));
