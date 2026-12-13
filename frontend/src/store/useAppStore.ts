import { create } from "zustand";
import { api } from "@/lib/api";
import { createSharedSSE } from "@/lib/sseManager";
import type {
  ActiveTab,
  AppSettings,
  CookiesResponse,
  HistoryCounts,
  HistoryStatusFilter,
  LogEntry,
  MetaResponse,
  PotStatus,
  ReviewDraft,
  TaskItem,
  ThemeMode,
  WorkerSnapshot,
} from "@/types/api";

export type HistoryViewMode = "grid" | "list";
export type SettingsSection = "credentials" | "ai" | "network" | "workflow" | "prompts";
export type { HistoryCounts };

const INITIAL_WORKER: WorkerSnapshot = {
  paused: false,
  pause_reason: "",
  cooldown_remaining: 0,
  current_task_id: null,
  progress: {},
  stages: { preprocess: null, download: null, upload: null },
  progress_by_task: {},
  predownload_queue: [],
  review: {
    task_id: null,
    remaining: null,
    countdown_paused: false,
    waiting_downstream: false,
  },
};

const THEME_STORAGE_KEY = "bilisync-theme";
const HISTORY_VIEW_KEY = "bilisync-history-view";
const LOG_HEIGHT_KEY = "bilisync-log-height";

function readStoredTheme(): ThemeMode {
  try {
    const val = localStorage.getItem(THEME_STORAGE_KEY);
    if (val === "light" || val === "dark" || val === "system") return val;
  } catch {
    // ignore storage errors
  }
  return "system";
}

function readStoredHistoryView(): HistoryViewMode {
  try {
    const val = localStorage.getItem(HISTORY_VIEW_KEY);
    if (val === "grid" || val === "list") return val;
  } catch {
    // ignore
  }
  return "grid";
}

function readStoredLogHeight(): number {
  try {
    const val = Number(localStorage.getItem(LOG_HEIGHT_KEY));
    if (Number.isFinite(val) && val >= 160 && val <= 520) return val;
  } catch {
    // ignore
  }
  return 240;
}

export function applyThemeClass(mode: ThemeMode): void {
  const prefersDark =
    typeof window !== "undefined" &&
    window.matchMedia &&
    window.matchMedia("(prefers-color-scheme: dark)").matches;
  const isDark = mode === "dark" || (mode === "system" && prefersDark);
  document.documentElement.classList.toggle("dark", isDark);
}

let stateReqSeq = 0;
let historyReqSeq = 0;
let sseCleanup: (() => void) | null = null;
const detailFetchInflight = new Set<number>();
const DESYNC_REFRESH_COOLDOWN_MS = 1500;

function isQueueOutOfSyncWithWorker(queue: TaskItem[], worker: WorkerSnapshot): boolean {
  const byId = new Map<number, TaskItem>();
  for (const t of queue) {
    byId.set(t.id, t);
  }

  const dlId = worker.stages?.download;
  if (dlId !== null && dlId !== undefined) {
    const t = byId.get(dlId);
    const progStage = worker.progress_by_task?.[String(dlId)]?.stage;
    if (!t || (progStage === "downloading" && t.status !== "downloading")) {
      return true;
    }
  }

  const upId = worker.stages?.upload;
  if (upId !== null && upId !== undefined) {
    const t = byId.get(upId);
    const progStage = worker.progress_by_task?.[String(upId)]?.stage;
    if (!t || (progStage === "uploading" && t.status !== "uploading")) {
      return true;
    }
  }

  const preId = worker.stages?.preprocess;
  if (preId !== null && preId !== undefined) {
    const t = byId.get(preId);
    const progStage = worker.progress_by_task?.[String(preId)]?.stage;
    if (
      !t ||
      (progStage === "extracting" && t.status !== "extracting") ||
      (progStage === "rewriting" && t.status !== "rewriting")
    ) {
      return true;
    }
  }

  for (const t of queue) {
    if (t.status === "downloading" && worker.stages?.download !== t.id) return true;
    if (t.status === "uploading" && worker.stages?.upload !== t.id) return true;
    if ((t.status === "extracting" || t.status === "rewriting") && worker.stages?.preprocess !== t.id) {
      return true;
    }
  }

  return false;
}

interface AppStore {
  booted: boolean;
  activeTab: ActiveTab;
  settingsSection: SettingsSection;
  theme: ThemeMode;
  logDrawerOpen: boolean;
  logDrawerHeight: number;
  sseDisconnected: boolean;

  meta: MetaResponse | null;
  settings: AppSettings | null;
  worker: WorkerSnapshot;
  queue: TaskItem[];
  history: TaskItem[];
  historyTotal: number;
  historyCounts: HistoryCounts;
  historyPage: number;
  historyPageSize: number;
  historyTotalPages: number;
  historyFilter: HistoryStatusFilter;
  historyQuery: string;
  historyLoading: boolean;
  historyViewMode: HistoryViewMode;
  cookies: CookiesResponse | null;
  pot: PotStatus | null;
  logs: LogEntry[];

  activeReviewId: number | null;
  reviewDrafts: Record<number, ReviewDraft>;
  pauseToggling: boolean;

  setActiveTab: (tab: ActiveTab) => void;
  setSettingsSection: (section: SettingsSection) => void;
  navigateToSettings: (section: SettingsSection) => void;
  setTheme: (theme: ThemeMode) => void;
  toggleLogDrawer: () => void;
  setLogDrawerOpen: (open: boolean) => void;
  setLogDrawerHeight: (height: number) => void;
  setHistoryFilter: (filter: HistoryStatusFilter) => void;
  setHistoryQuery: (query: string) => void;
  setHistoryPage: (page: number) => void;
  setHistoryPageSize: (pageSize: number) => void;
  setHistoryViewMode: (mode: HistoryViewMode) => void;
  setActiveReviewId: (id: number | null) => void;
  setReviewDraft: (taskId: number, draft: ReviewDraft) => void;
  clearReviewDraft: (taskId: number) => void;
  clearLogs: () => void;

  boot: () => Promise<void>;
  connectSSE: () => () => void;
  loadState: () => Promise<void>;
  loadTaskDetail: (taskId: number) => Promise<void>;
  loadHistory: (
    overrideFilter?: HistoryStatusFilter,
    overrideQuery?: string,
    overridePage?: number,
    overridePageSize?: number
  ) => Promise<void>;
  loadHistoryCounts: () => Promise<void>;
  loadMeta: () => Promise<void>;
  loadSettings: () => Promise<void>;
  loadCookies: () => Promise<void>;
  loadPotStatus: () => Promise<void>;
  loadLogs: () => Promise<void>;
  setWorker: (worker: WorkerSnapshot) => void;
  setSettings: (settings: AppSettings) => void;
  toggleQueuePause: (targetPaused?: boolean) => Promise<WorkerSnapshot | null>;
}

export const useAppStore = create<AppStore>((set, get) => ({
  booted: false,
  activeTab: "queue",
  settingsSection: "credentials",
  theme: readStoredTheme(),
  logDrawerOpen: false,
  logDrawerHeight: readStoredLogHeight(),
  sseDisconnected: false,

  meta: null,
  settings: null,
  worker: INITIAL_WORKER,
  queue: [],
  history: [],
  historyTotal: 0,
  historyCounts: { all: 0, done: 0, failed: 0, skipped: 0 },
  historyPage: 1,
  historyPageSize: 24,
  historyTotalPages: 1,
  historyFilter: "",
  historyQuery: "",
  historyLoading: false,
  historyViewMode: readStoredHistoryView(),
  cookies: null,
  pot: null,
  logs: [],

  activeReviewId: null,
  reviewDrafts: {},
  pauseToggling: false,

  setActiveTab: (tab) => {
    set({ activeTab: tab });
    if (tab === "history") {
      get().loadHistory().catch(() => {});
    } else if (tab === "settings") {
      get().loadMeta().catch(() => {});
      get().loadSettings().catch(() => {});
      get().loadCookies().catch(() => {});
      get().loadPotStatus().catch(() => {});
    }
  },

  setSettingsSection: (section) => set({ settingsSection: section }),

  navigateToSettings: (section) => {
    set({ activeTab: "settings", settingsSection: section });
    get().loadMeta().catch(() => {});
    get().loadSettings().catch(() => {});
    get().loadCookies().catch(() => {});
    get().loadPotStatus().catch(() => {});
  },

  setTheme: (theme) => {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // ignore
    }
    applyThemeClass(theme);
    set({ theme });
  },

  toggleLogDrawer: () => {
    const next = !get().logDrawerOpen;
    set({ logDrawerOpen: next });
    if (next && get().logs.length === 0) {
      get().loadLogs().catch(() => {});
    }
  },

  setLogDrawerOpen: (open) => {
    set({ logDrawerOpen: open });
    if (open && get().logs.length === 0) {
      get().loadLogs().catch(() => {});
    }
  },

  setLogDrawerHeight: (height) => {
    const clamped = Math.round(Math.max(160, Math.min(520, height)));
    try {
      localStorage.setItem(LOG_HEIGHT_KEY, String(clamped));
    } catch {
      // ignore
    }
    set({ logDrawerHeight: clamped });
  },

  setHistoryFilter: (filter) => {
    set({ historyFilter: filter, historyPage: 1 });
    get().loadHistory(filter, get().historyQuery, 1).catch(() => {});
  },

  setHistoryQuery: (query) => {
    set({ historyQuery: query, historyPage: 1 });
  },

  setHistoryPage: (page) => {
    const safePage = Math.max(1, page);
    set({ historyPage: safePage });
    get().loadHistory(undefined, undefined, safePage).catch(() => {});
  },

  setHistoryPageSize: (pageSize) => {
    set({ historyPageSize: pageSize, historyPage: 1 });
    get().loadHistory(undefined, undefined, 1, pageSize).catch(() => {});
  },

  setHistoryViewMode: (mode) => {
    try {
      localStorage.setItem(HISTORY_VIEW_KEY, mode);
    } catch {
      // ignore
    }
    set({ historyViewMode: mode });
  },

  setActiveReviewId: (id) => set({ activeReviewId: id }),

  setReviewDraft: (taskId, draft) =>
    set((s) => ({
      reviewDrafts: { ...s.reviewDrafts, [taskId]: draft },
    })),

  clearReviewDraft: (taskId) =>
    set((s) => {
      if (!(taskId in s.reviewDrafts)) return s;
      const next = { ...s.reviewDrafts };
      delete next[taskId];
      return { reviewDrafts: next };
    }),

  clearLogs: () => set({ logs: [] }),

  setWorker: (worker) => set({ worker }),
  setSettings: (settings) => set({ settings }),

  toggleQueuePause: async (targetPaused) => {
    if (get().pauseToggling) return null;
    const wantPaused = targetPaused !== undefined ? targetPaused : !get().worker.paused;
    set({ pauseToggling: true });
    try {
      const next = wantPaused ? await api.pauseQueue() : await api.resumeQueue();
      set({ worker: next });
      return next;
    } finally {
      set({ pauseToggling: false });
    }
  },

  loadState: async () => {
    const seq = ++stateReqSeq;
    const data = await api.getState(true);
    if (seq !== stateReqSeq) return;

    const reviewTasks = data.queue.filter((t) => t.status === "awaiting_review");
    const reviewIdSet = new Set(reviewTasks.map((t) => t.id));

    set((s) => {
      // Preserve previously fetched full descriptions when task updated_at is unchanged
      const prevById = new Map<number, TaskItem>();
      for (const item of s.queue) {
        if (item.details_loaded !== false) prevById.set(item.id, item);
      }
      const mergedQueue = data.queue.map((item) => {
        if (item.details_loaded === false) {
          const prev = prevById.get(item.id);
          if (prev && prev.updated_at === item.updated_at) {
            return {
              ...item,
              original_description: prev.original_description,
              review_description: prev.review_description,
              details_loaded: true,
            };
          }
        }
        return item;
      });

      const nextDrafts: Record<number, ReviewDraft> = {};
      for (const [k, v] of Object.entries(s.reviewDrafts)) {
        const id = Number(k);
        if (reviewIdSet.has(id)) nextDrafts[id] = v;
      }
      const nextActive =
        s.activeReviewId !== null && reviewIdSet.has(s.activeReviewId)
          ? s.activeReviewId
          : reviewTasks[0]?.id ?? null;

      return {
        worker: data.worker,
        queue: mergedQueue,
        activeReviewId: nextActive,
        reviewDrafts: nextDrafts,
      };
    });
  },

  loadTaskDetail: async (taskId: number) => {
    if (detailFetchInflight.has(taskId)) return;
    detailFetchInflight.add(taskId);
    try {
      const full = await api.getTask(taskId);
      set((s) => ({
        queue: s.queue.map((t) =>
          t.id === taskId ? { ...t, ...full, details_loaded: true } : t
        ),
      }));
    } catch {
      // ignore transient detail fetch errors
    } finally {
      detailFetchInflight.delete(taskId);
    }
  },

  loadHistory: async (overrideFilter, overrideQuery, overridePage, overridePageSize) => {
    const seq = ++historyReqSeq;
    const filter = overrideFilter !== undefined ? overrideFilter : get().historyFilter;
    const query = overrideQuery !== undefined ? overrideQuery : get().historyQuery;
    const page = overridePage !== undefined ? overridePage : get().historyPage;
    const pageSize = overridePageSize !== undefined ? overridePageSize : get().historyPageSize;
    set({ historyLoading: true });
    try {
      const data = await api.getHistory(filter, query, page, pageSize);
      if (seq !== historyReqSeq) return;
      set((s) => ({
        history: data.items,
        historyTotal: data.total,
        historyPage: data.page,
        historyPageSize: data.page_size,
        historyTotalPages: data.total_pages,
        historyCounts: data.counts ?? s.historyCounts,
        historyLoading: false,
      }));
    } catch {
      if (seq === historyReqSeq) set({ historyLoading: false });
    }
  },

  loadHistoryCounts: async () => {
    try {
      const counts = await api.getHistoryCounts();
      set({ historyCounts: counts });
    } catch {
      // ignore non-critical stats refresh failures
    }
  },

  loadMeta: async () => {
    const meta = await api.getMeta();
    set({ meta });
  },

  loadSettings: async () => {
    const settings = await api.getSettings();
    set({ settings });
  },

  loadCookies: async () => {
    const cookies = await api.getCookies();
    set({ cookies });
  },

  loadPotStatus: async () => {
    const pot = await api.getPotStatus();
    set({ pot });
  },

  loadLogs: async () => {
    const data = await api.getLogs(200);
    set({ logs: data.items });
  },

  boot: async () => {
    applyThemeClass(get().theme);
    const [meta, settings] = await Promise.all([api.getMeta(), api.getSettings()]);
    set({ meta, settings });
    await Promise.all([
      get().loadState(),
      get().loadLogs().catch(() => {}),
      get().loadCookies().catch(() => {}),
      get().loadPotStatus().catch(() => {}),
      get().loadHistoryCounts().catch(() => {}),
    ]);
    set({ booted: true });
  },

  connectSSE: () => {
    if (sseCleanup) {
      sseCleanup();
      sseCleanup = null;
    }
    let openedOnce = false;
    let lastDesyncSyncAt = 0;
    let refreshTimer: number | null = null;
    let logFlushTimer: number | null = null;
    let pendingLogs: LogEntry[] = [];

    const scheduleRefresh = () => {
      if (refreshTimer !== null) return;
      refreshTimer = window.setTimeout(() => {
        refreshTimer = null;
        get().loadState().catch(() => {});
        if (get().activeTab === "history") {
          get().loadHistory().catch(() => {});
        }
      }, 120);
    };

    const flushLogs = () => {
      logFlushTimer = null;
      if (pendingLogs.length === 0) return;
      const batch = pendingLogs;
      pendingLogs = [];
      set((s) => {
        const merged =
          s.logs.length + batch.length > 200
            ? [...s.logs, ...batch].slice(-200)
            : [...s.logs, ...batch];
        return { logs: merged };
      });
    };

    const stopShared = createSharedSSE({
      onOpen: () => {
        const wasDisconnected = get().sseDisconnected;
        if (wasDisconnected) set({ sseDisconnected: false });
        if (openedOnce || !get().meta) {
          get().loadMeta().catch(() => {});
        }
        if (openedOnce || !get().settings) {
          get().loadSettings().catch(() => {});
        }
        scheduleRefresh();
        if (openedOnce && get().activeTab === "history") {
          get().loadHistory().catch(() => {});
        }
        openedOnce = true;
      },
      onError: () => {
        if (!get().sseDisconnected) set({ sseDisconnected: true });
      },
      onState: (worker) => {
        set({ worker });
        if ((get().booted || get().queue.length > 0) && isQueueOutOfSyncWithWorker(get().queue, worker)) {
          const now = Date.now();
          if (now - lastDesyncSyncAt >= DESYNC_REFRESH_COOLDOWN_MS) {
            lastDesyncSyncAt = now;
            scheduleRefresh();
          }
        }
      },
      onRefresh: () => {
        scheduleRefresh();
      },
      onLog: (entry) => {
        pendingLogs.push(entry);
        if (logFlushTimer === null) {
          logFlushTimer = window.setTimeout(flushLogs, 100);
        }
      },
    });

    const teardown = () => {
      if (refreshTimer !== null) window.clearTimeout(refreshTimer);
      if (logFlushTimer !== null) window.clearTimeout(logFlushTimer);
      pendingLogs = [];
      stopShared();
      if (sseCleanup === teardown) sseCleanup = null;
    };
    sseCleanup = teardown;
    return teardown;
  },
}));
