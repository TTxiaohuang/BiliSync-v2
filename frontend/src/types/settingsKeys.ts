/**
 * Canonical list of settings keys matching app/config.py DEFAULT_SETTINGS.
 * Checked by tests/test_core.py to guarantee frontend/backend parity.
 */
export const SETTINGS_KEYS = [
  "provider",
  "model_name",
  "api_key",
  "api_base_url",
  "proxy",
  "bilibili_proxy",
  "bilibili_upload_line",
  "ai_proxy",
  "youtube_cookie_mode",
  "youtube_quality",
  "pot_enabled",
  "pot_base_url",
  "fallback_tid",
  "require_review",
  "review_timeout_seconds",
  "upload_interval_minutes",
  "jitter_ratio",
  "max_retries",
  "base_retry_delay",
  "download_timeout_seconds",
  "auto_predownload",
  "auto_cleanup_files",
  "ramdisk_enabled",
  "ramdisk_path",
  "ramdisk_max_video_mb",
  "default_batch_limit",
  "rewrite_prompt",
  "tid_prompt",
] as const;

export type SettingKey = (typeof SETTINGS_KEYS)[number];
