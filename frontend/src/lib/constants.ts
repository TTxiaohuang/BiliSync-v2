import type { TaskStatus } from "@/types/api";
import type { BadgeProps } from "@/components/ui/badge";

export const STATUS_META: Record<TaskStatus, { label: string; variant: BadgeProps["variant"] }> = {
  pending: { label: "等待预处理", variant: "muted" },
  extracting: { label: "提取元数据", variant: "cyan" },
  rewriting: { label: "AI 改写中", variant: "pink" },
  awaiting_review: { label: "待审核", variant: "pink" },
  ready_to_download: { label: "已审核·待下载", variant: "cyan" },
  downloading: { label: "下载中", variant: "cyan" },
  ready_to_upload: { label: "已预下载·待上传", variant: "ok" },
  uploading: { label: "上传中", variant: "cyan" },
  done: { label: "已上传", variant: "ok" },
  failed: { label: "失败", variant: "danger" },
  skipped: { label: "已跳过", variant: "muted" },
};

export const UPLOAD_LINE_OPTIONS = [
  { value: "auto", label: "智能测速优选（推荐：1MB 真实测速 + 慢速自动切线）" },
  { value: "bldsa", label: "bldsa（B 站自建加速，通常最快）" },
  { value: "akbd", label: "akbd（百度云新线路）" },
  { value: "estx", label: "estx（腾讯云新线路）" },
  { value: "tx", label: "tx（腾讯云线路）" },
  { value: "bda2", label: "bda2（百度云老线路，易限速）" },
] as const;

export const YOUTUBE_COOKIE_MODES = [
  { value: "auto", label: "智能模式（推荐：有效才携带，失效自动无 Cookie + PO Token）" },
  { value: "none", label: "纯 PO Token（不携带 Cookies，适合公开视频）" },
  { value: "file_only", label: "强制仅用已导入文件（需要下载年龄限制/会员视频时）" },
] as const;

export const YOUTUBE_QUALITY_OPTIONS = [
  { value: "best", label: "最高画质（默认：4K/最高码率原画）" },
  { value: "1080p", label: "1080p 上限（节省流量与上传时间）" },
  { value: "mp4_best", label: "MP4 / H.264 最高画质优先（B 站转码兼容性最佳）" },
  { value: "mp4_1080p", label: "MP4 / H.264 1080p 上限（体积小、上传快）" },
] as const;
