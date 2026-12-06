export type TaskStatus =
  | "pending"
  | "extracting"
  | "rewriting"
  | "awaiting_review"
  | "ready_to_download"
  | "downloading"
  | "ready_to_upload"
  | "uploading"
  | "done"
  | "failed"
  | "skipped";

export type HistoryStatusFilter = "" | "done" | "failed" | "skipped";

export type ActiveTab = "queue" | "history" | "settings";

export type ThemeMode = "light" | "dark" | "system";

export interface TaskItem {
  id: number;
  video_id: string;
  url: string;
  source_type: string;
  status: TaskStatus;
  priority: number;
  reviewed: boolean;
  original_title: string;
  original_description: string;
  original_tags: string[];
  thumbnail_url: string;
  review_title: string;
  review_description: string;
  review_tags: string[];
  review_tid: number;
  tid_reason: string;
  video_path: string;
  bvid: string;
  aid: string;
  retry_count: number;
  next_retry_at: string | null;
  error: string;
  error_kind: string;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
  details_loaded?: boolean;
}

export interface TaskProgress {
  task_id: number;
  stage: string;
  percent: number;
  message: string;
}

export interface ReviewSnapshot {
  task_id: number | null;
  remaining: number | null;
  countdown_paused: boolean;
  waiting_downstream: boolean;
}

export interface WorkerSnapshot {
  paused: boolean;
  pause_reason: string;
  cooldown_remaining: number;
  current_task_id: number | null;
  progress: Partial<TaskProgress>;
  stages?: {
    preprocess: number | null;
    download: number | null;
    upload: number | null;
  };
  progress_by_task?: Record<string, TaskProgress>;
  predownload_queue?: number[];
  review: ReviewSnapshot;
}

export interface StateResponse {
  worker: WorkerSnapshot;
  queue: TaskItem[];
}

export interface HistoryCounts {
  all: number;
  done: number;
  failed: number;
  skipped: number;
}

export interface HistoryResponse {
  items: TaskItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  counts?: HistoryCounts;
}

export interface ProviderPreset {
  label: string;
  default_model: string;
  default_base_url: string;
}

export interface BilibiliCategoryLeaf {
  tid: number;
  name: string;
}

export interface BilibiliCategoryGroup {
  label: string;
  children: BilibiliCategoryLeaf[];
}

export interface MetaResponse {
  providers: Record<string, ProviderPreset>;
  categories: BilibiliCategoryGroup[];
  default_rewrite_prompt: string;
  default_tid_prompt: string;
}

export interface AppSettings {
  provider: string;
  model_name: string;
  api_key: string;
  api_key_configured?: boolean;
  api_key_masked?: string;
  api_base_url: string;
  proxy: string;
  bilibili_proxy: string;
  bilibili_upload_line: string;
  ai_proxy: string;
  youtube_cookie_mode: "auto" | "file_only" | "none";
  youtube_quality: "best" | "1080p" | "mp4_best" | "mp4_1080p";
  pot_enabled: boolean;
  pot_base_url: string;
  fallback_tid: number;
  require_review: boolean;
  review_timeout_seconds: number;
  upload_interval_minutes: number;
  jitter_ratio: number;
  max_retries: number;
  base_retry_delay: number;
  download_timeout_seconds: number;
  auto_predownload: boolean;
  auto_cleanup_files: boolean;
  ramdisk_enabled: boolean;
  ramdisk_path: string;
  ramdisk_max_video_mb: number;
  default_batch_limit: number;
  rewrite_prompt: string;
  tid_prompt: string;
}

export interface CookieStatus {
  kind: "bilibili" | "youtube";
  exists: boolean;
  filename?: string;
  size_bytes?: number;
  updated_at?: string;
  has_refresh_token?: boolean;
}

export interface CookiesResponse {
  bilibili: CookieStatus;
  youtube: CookieStatus;
}

export interface PotStatus {
  ok: boolean;
  running: boolean;
  managed: boolean;
  plugin_installed: boolean;
  binary_found: boolean;
  binary_path: string;
  base_url: string;
  version: string;
  message: string;
  pot_enabled?: boolean;
  youtube_cookie_mode?: string;
}

export interface EnqueueResponse {
  source_type: string;
  added_count: number;
  skipped_count: number;
  added: TaskItem[];
  skipped: Array<{ video_id: string; url: string; reason: string }>;
}

export interface BatchEnqueueResponse {
  ok: boolean;
  added_count: number;
  skipped_count: number;
  failed: Array<{ url: string; error: string }>;
}

export interface BatchReviewResponse {
  ok: boolean;
  processed_count: number;
  failed_count: number;
  tasks: TaskItem[];
  failed: Array<{ task_id: number; error: string }>;
}

export interface BatchRetryResponse {
  ok: boolean;
  retried_count: number;
  tasks: TaskItem[];
}

export interface PredownloadResponse {
  ok: boolean;
  queued: boolean;
  already_downloaded: boolean;
  paused: boolean;
  busy?: boolean;
  task: TaskItem;
  worker: WorkerSnapshot;
}

export interface QrStartResponse {
  ok: boolean;
  session_id: string;
  qr_data_url: string;
  state: string;
  message: string;
}

export interface QrPollResponse {
  ok: boolean;
  state: "scan" | "confirm" | "done" | "timeout" | "error";
  uname?: string;
  has_refresh_token?: boolean;
  message?: string;
  error?: string;
}

export interface TestResultResponse {
  ok: boolean;
  message?: string;
  error?: string;
  refreshed?: boolean;
  reason?: string;
  latency_ms?: number;
  model?: string;
}

export interface RamdiskCheckResponse {
  ok: boolean;
  path: string;
  exists: boolean;
  writable: boolean;
  same_as_default: boolean;
  total_bytes: number;
  free_bytes: number;
  total_gb: number;
  free_gb: number;
  recommended_max_video_mb: number;
  message: string;
}

export interface LogEntry {
  id: number;
  ts: string;
  level: string;
  logger: string;
  message: string;
}

export interface ReviewDraft {
  title: string;
  description: string;
  tags: string[];
  tid: number;
  dirty: boolean;
}
