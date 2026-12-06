import type {
  AppSettings,
  BatchEnqueueResponse,
  BatchRetryResponse,
  BatchReviewResponse,
  CookiesResponse,
  EnqueueResponse,
  HistoryCounts,
  HistoryResponse,
  HistoryStatusFilter,
  LogEntry,
  MetaResponse,
  PotStatus,
  PredownloadResponse,
  QrPollResponse,
  QrStartResponse,
  RamdiskCheckResponse,
  StateResponse,
  TaskItem,
  TestResultResponse,
  WorkerSnapshot,
} from "@/types/api";

export async function apiFetch<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("X-Requested-With")) {
    headers.set("X-Requested-With", "BiliSync");
  }
  const res = await fetch(url, { ...init, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail =
      typeof data?.detail === "string"
        ? data.detail
        : typeof data?.error === "string"
        ? data.error
        : `请求失败 (${res.status})`;
    throw new Error(detail);
  }
  return data as T;
}

export const api = {
  getMeta: () => apiFetch<MetaResponse>("/api/meta"),
  getState: (compact = true) =>
    apiFetch<StateResponse>(compact ? "/api/state?compact=1" : "/api/state"),
  getTask: (taskId: number) => apiFetch<TaskItem>(`/api/tasks/${taskId}`),
  getSettings: () => apiFetch<AppSettings>("/api/settings"),
  putSettings: (payload: Partial<AppSettings> & { clear_api_key?: boolean }) =>
    apiFetch<AppSettings>("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  testAi: (payload: {
    provider?: string;
    model_name?: string;
    api_key?: string;
    api_base_url?: string;
    ai_proxy?: string;
  }) =>
    apiFetch<TestResultResponse>("/api/settings/test-ai", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  checkRamdisk: (payload?: { ramdisk_path?: string }) =>
    apiFetch<RamdiskCheckResponse>("/api/settings/check-ramdisk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload ?? {}),
    }),

  getHistory: (
    status: HistoryStatusFilter = "",
    q = "",
    page = 1,
    pageSize = 50
  ) => {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (q.trim()) params.set("q", q.trim());
    params.set("page", String(page));
    params.set("page_size", String(pageSize));
    return apiFetch<HistoryResponse>(`/api/history?${params.toString()}`);
  },
  getHistoryCounts: () => apiFetch<HistoryCounts>("/api/history/counts"),

  getLogs: (limit = 200) => apiFetch<{ items: LogEntry[] }>(`/api/logs?limit=${limit}`),

  enqueueTask: (url: string, limit: number) =>
    apiFetch<EnqueueResponse>("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, limit }),
    }),

  batchEnqueueTasks: (urls: string[], limit: number) =>
    apiFetch<BatchEnqueueResponse>("/api/tasks/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ urls, limit }),
    }),

  submitReview: (
    taskId: number,
    payload: {
      action: "approve" | "skip" | "cancel";
      title?: string;
      description?: string;
      tags?: string[];
      tid?: number;
    }
  ) =>
    apiFetch<{ ok: boolean; task: TaskItem }>(`/api/tasks/${taskId}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  batchSubmitReview: (
    items: Array<{
      task_id: number;
      action: "approve" | "skip" | "cancel";
      title?: string;
      description?: string;
      tags?: string[];
      tid?: number;
    }>
  ) =>
    apiFetch<BatchReviewResponse>("/api/tasks/batch-review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items }),
    }),

  pauseReviewTimer: (taskId: number) =>
    apiFetch<{ ok: boolean }>(`/api/tasks/${taskId}/review/pause-timer`, { method: "POST" }),

  regenerateAi: (taskId: number) =>
    apiFetch<{ ok: boolean; task: TaskItem }>(`/api/tasks/${taskId}/regenerate-ai`, { method: "POST" }),

  pinTask: (taskId: number) =>
    apiFetch<{ ok: boolean; task: TaskItem }>(`/api/tasks/${taskId}/pin`, { method: "POST" }),

  predownloadTask: (taskId: number) =>
    apiFetch<PredownloadResponse>(`/api/tasks/${taskId}/predownload`, { method: "POST" }),

  cancelPredownloadTask: (taskId: number) =>
    apiFetch<{ ok: boolean; removed: boolean; worker: WorkerSnapshot }>(
      `/api/tasks/${taskId}/predownload`,
      { method: "DELETE" }
    ),

  retryTask: (taskId: number, reReview = false) =>
    apiFetch<{ ok: boolean; task: TaskItem }>(`/api/tasks/${taskId}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ re_review: reReview }),
    }),

  batchRetryTasks: (taskIds: number[], reReview = false) =>
    apiFetch<BatchRetryResponse>("/api/tasks/batch-retry", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_ids: taskIds, re_review: reReview }),
    }),

  cancelTask: (taskId: number) =>
    apiFetch<{ ok: boolean }>(`/api/tasks/${taskId}/cancel`, { method: "POST" }),

  deleteTask: (taskId: number) =>
    apiFetch<{ ok: boolean; removed_files?: string[] }>(`/api/tasks/${taskId}`, { method: "DELETE" }),

  pauseQueue: () => apiFetch<WorkerSnapshot>("/api/queue/pause", { method: "POST" }),
  resumeQueue: () => apiFetch<WorkerSnapshot>("/api/queue/resume", { method: "POST" }),
  skipCooldown: () => apiFetch<WorkerSnapshot>("/api/queue/skip-cooldown", { method: "POST" }),
  clearPending: () => apiFetch<{ removed: number }>("/api/queue/pending", { method: "DELETE" }),

  getCookies: () => apiFetch<CookiesResponse>("/api/cookies"),
  uploadCookie: (kind: "bilibili" | "youtube", file: File) => {
    const fd = new FormData();
    fd.append("kind", kind);
    fd.append("file", file);
    return apiFetch<TestResultResponse>("/api/cookies/upload", { method: "POST", body: fd });
  },
  testCookie: (kind: "bilibili" | "youtube") =>
    apiFetch<TestResultResponse>(`/api/cookies/test/${kind}`, { method: "POST" }),
  refreshBilibiliCookie: () =>
    apiFetch<TestResultResponse>("/api/cookies/bilibili/refresh", { method: "POST" }),
  startBiliQr: () => apiFetch<QrStartResponse>("/api/cookies/bilibili/qr/start", { method: "POST" }),
  pollBiliQr: (sessionId: string) =>
    apiFetch<QrPollResponse>(`/api/cookies/bilibili/qr/poll/${encodeURIComponent(sessionId)}`),
  cancelBiliQr: (sessionId: string) =>
    apiFetch<{ ok: boolean }>(`/api/cookies/bilibili/qr/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    }),

  getPotStatus: () => apiFetch<PotStatus>("/api/pot/status"),
  startPot: () => apiFetch<PotStatus>("/api/pot/start", { method: "POST" }),
  stopPot: () => apiFetch<PotStatus>("/api/pot/stop", { method: "POST" }),
};
