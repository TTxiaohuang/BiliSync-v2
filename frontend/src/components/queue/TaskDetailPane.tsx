import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ArrowUpToLine,
  Check,
  CheckCircle2,
  Clock,
  CloudUpload,
  Download,
  ExternalLink,
  Hash,
  Sparkles,
  Trash2,
  UserCheck,
} from "lucide-react";
import { toast } from "sonner";
import { findCategoryDisplay } from "@/components/queue/CategoryCombobox";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmButton } from "@/components/ui/confirm-button";
import { VideoThumb } from "@/components/ui/VideoThumb";
import { api } from "@/lib/api";
import { STATUS_META } from "@/lib/constants";
import { cn, safeHref } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { TaskItem, TaskStatus } from "@/types/api";

interface TaskDetailPaneProps {
  task: TaskItem | null;
  reviewCount: number;
  onJumpToReview: () => void;
}

const PIPELINE_STATUSES = new Set<TaskStatus>([
  "uploading",
  "ready_to_upload",
  "downloading",
  "extracting",
  "rewriting",
]);

function getStageStepIndex(status: TaskStatus): number {
  switch (status) {
    case "pending":
      return 0;
    case "extracting":
    case "rewriting":
      return 1;
    case "awaiting_review":
      return 2;
    case "ready_to_download":
    case "downloading":
      return 3;
    case "ready_to_upload":
    case "uploading":
    case "done":
      return 4;
    default:
      return 0;
  }
}

export function TaskDetailPane({
  task,
  reviewCount,
  onJumpToReview,
}: TaskDetailPaneProps) {
  const taskId = task?.id ?? -1;
  const isTaskBuffered = task?.status === "ready_to_upload";
  const isTaskPipeline = task ? PIPELINE_STATUSES.has(task.status) : false;

  const meta = useAppStore((s) => s.meta);
  const settings = useAppStore((s) => s.settings);
  const setWorker = useAppStore((s) => s.setWorker);
  const loadState = useAppStore((s) => s.loadState);
  const loadTaskDetail = useAppStore((s) => s.loadTaskDetail);

  useEffect(() => {
    if (task && task.details_loaded === false) {
      loadTaskDetail(task.id).catch(() => {});
    }
  }, [task, loadTaskDetail]);
  const isQueued = useAppStore((s) =>
    taskId > 0 ? Boolean(s.worker.predownload_queue?.includes(taskId)) : false
  );
  const prog = useAppStore((s) => {
    if (!isTaskPipeline || isTaskBuffered || taskId <= 0) return null;
    const byTask = s.worker.progress_by_task?.[String(taskId)];
    if (byTask) return byTask;
    if (s.worker.progress?.task_id === taskId) return s.worker.progress;
    return null;
  });
  const bufferedHint = useAppStore((s) => {
    if (!isTaskBuffered) return "";
    if (s.worker.cooldown_remaining > 0) {
      return "视频与封面已预下载就绪，防风控冷却结束后将自动上传";
    }
    if (s.worker.stages?.upload) {
      return "视频与封面已预下载就绪，等待当前投稿通道空闲";
    }
    return "视频与封面已预下载就绪，即将开始投稿";
  });

  const [busy, setBusy] = useState(false);

  const categoryDisplay = useMemo(
    () => (task?.review_tid ? findCategoryDisplay(meta?.categories ?? [], task.review_tid) : null),
    [meta?.categories, task?.review_tid]
  );

  // Empty Workbench State
  if (!task) {
    return (
      <Card className="flex h-full min-h-[340px] flex-col items-center justify-center p-6 text-center">
        <span className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-gradient-to-br from-[#FB7299]/18 to-[#00AEEC]/18 text-primary">
          <Sparkles className="h-6 w-6" />
        </span>
        <h2 className="text-base font-bold tracking-tight text-foreground">
          搬运工作台整装待发
        </h2>
        <p className="mt-1.5 max-w-md text-xs leading-relaxed text-muted-foreground">
          在顶部输入框粘贴 YouTube 单视频、播放列表或频道链接，或在页面空白处直接按{" "}
          <kbd className="rounded border border-border bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-foreground">
            Ctrl+V
          </kbd>{" "}
          极速入队。任务将自动进入左侧队列流，点击任意任务即可在此处查看详情或审稿。
        </p>

        {settings && (
          <div className="mt-5 grid w-full max-w-lg grid-cols-3 gap-2.5 text-left">
            <div className="rounded-xl border border-border/75 bg-secondary/35 p-3">
              <div className="text-[11px] text-muted-foreground">人工审稿</div>
              <div className="mt-0.5 text-xs font-semibold text-foreground">
                {settings.require_review
                  ? `已开启 · ${settings.review_timeout_seconds}s 放行`
                  : "自动直发"}
              </div>
            </div>
            <div className="rounded-xl border border-border/75 bg-secondary/35 p-3">
              <div className="text-[11px] text-muted-foreground">自动预下载</div>
              <div className="mt-0.5 text-xs font-semibold text-foreground">
                {settings.auto_predownload ? "已开启缓冲" : "手动触发"}
              </div>
            </div>
            <div className="rounded-xl border border-border/75 bg-secondary/35 p-3">
              <div className="text-[11px] text-muted-foreground">防风控间隔</div>
              <div className="mt-0.5 num-tabular text-xs font-semibold text-foreground">
                {settings.upload_interval_minutes} 分钟
              </div>
            </div>
          </div>
        )}
      </Card>
    );
  }

  const statusMeta = STATUS_META[task.status] ?? {
    label: task.status,
    variant: "muted" as const,
  };
  const isPipeline = PIPELINE_STATUSES.has(task.status);
  const isBuffered = task.status === "ready_to_upload";
  const isUploading = task.status === "uploading";
  const isRewriting = task.status === "rewriting" || task.status === "extracting";
  const isPreDownloaded = Boolean(task.video_path);

  const pct = isBuffered ? 100 : prog?.percent ?? 0;
  const progressMessage = isBuffered ? bufferedHint : prog?.message || statusMeta.label;

  const stepIndex = getStageStepIndex(task.status);
  const stages = [
    { id: 1, label: "AI 预处理", icon: Sparkles },
    { id: 2, label: "人工审稿", icon: UserCheck },
    { id: 3, label: "下载缓冲", icon: Download },
    { id: 4, label: "B站投稿", icon: CloudUpload },
  ];

  const handleCancel = async () => {
    setBusy(true);
    try {
      await api.cancelTask(task.id);
      toast.info("已发送取消请求");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "取消失败");
    } finally {
      setBusy(false);
    }
  };

  const handlePredownload = async () => {
    setBusy(true);
    try {
      const res = await api.predownloadTask(task.id);
      if (res.worker) setWorker(res.worker);
      if (res.already_downloaded) {
        toast.info("该任务视频已预下载到本地");
      } else if (res.paused) {
        toast.info("已标记预下载，恢复队列后将立即开始下载");
      } else if (res.busy) {
        toast.success("已加入预下载队列，当前下载完成后自动开始");
      } else {
        toast.success("已开始预下载该任务");
      }
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "预下载请求失败");
    } finally {
      setBusy(false);
    }
  };

  const handleCancelPredownload = async () => {
    setBusy(true);
    try {
      const res = await api.cancelPredownloadTask(task.id);
      if (res.worker) setWorker(res.worker);
      toast.info("已取消该任务的预下载排队");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "取消预下载排队失败");
    } finally {
      setBusy(false);
    }
  };

  const handlePin = async () => {
    setBusy(true);
    try {
      await api.pinTask(task.id);
      toast.success("已置顶该任务");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "置顶失败");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    setBusy(true);
    try {
      await api.deleteTask(task.id);
      toast.info("已删除任务");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "删除失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="animate-editorial-in flex h-full min-h-0 flex-col overflow-hidden">
      {/* Attention strip when there are pending human reviews */}
      {reviewCount > 0 && (
        <button
          type="button"
          onClick={onJumpToReview}
          className="flex shrink-0 items-center justify-between gap-2 border-b border-primary/25 bg-primary/[0.08] px-4 py-2 text-xs font-medium text-primary transition-colors hover:bg-primary/[0.13] cursor-pointer"
        >
          <span className="inline-flex items-center gap-2">
            <span className="relative flex h-2 w-2">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-primary opacity-75" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-primary" />
            </span>
            当前有 <strong className="num-tabular">{reviewCount}</strong> 条任务等待人工审稿
          </span>
          <span className="inline-flex items-center gap-1 font-semibold">
            立即前往审稿
            <ArrowRight className="h-3.5 w-3.5" />
          </span>
        </button>
      )}

      {/* Detail Header */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/75 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={statusMeta.variant} dot pulse={isPipeline && !isBuffered}>
            {statusMeta.label}
          </Badge>
          {isPreDownloaded && !isBuffered && <Badge variant="ok">已预下载</Badge>}
          {!isPreDownloaded && isQueued && <Badge variant="cyan">预下载排队中</Badge>}
          <span className="num-tabular font-mono text-xs text-muted-foreground">
            #{task.id} · {task.video_id}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <a
            href={safeHref(task.url)}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex h-7 items-center gap-1 rounded-lg border border-border/80 bg-background/70 px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:border-cyan/50 hover:text-cyan"
          >
            <span>YouTube 原页</span>
            <ExternalLink className="h-3 w-3" />
          </a>

          {isPipeline ? (
            <ConfirmButton
              size="xs"
              confirmLabel="确认取消?"
              disabled={busy}
              onConfirm={handleCancel}
              className="h-7"
            >
              取消任务
            </ConfirmButton>
          ) : (
            <>
              {!isPreDownloaded &&
                (isQueued ? (
                  <Button
                    size="xs"
                    variant="softCyan"
                    disabled={busy}
                    onClick={handleCancelPredownload}
                    className="h-7"
                  >
                    <Check className="h-3.5 w-3.5" />
                    已排队预下载
                  </Button>
                ) : (
                  <Button
                    size="xs"
                    variant="outline"
                    disabled={busy}
                    onClick={handlePredownload}
                    className="h-7"
                  >
                    <Download className="h-3.5 w-3.5" />
                    立即预下载
                  </Button>
                ))}
              <Button
                size="xs"
                variant="outline"
                disabled={busy}
                onClick={handlePin}
                className="h-7"
              >
                <ArrowUpToLine className="h-3.5 w-3.5" />
                置顶
              </Button>
              <ConfirmButton
                size="xs"
                variant="ghost"
                confirmLabel="确认删?"
                disabled={busy}
                onConfirm={handleDelete}
                className="h-7 text-muted-foreground hover:text-destructive"
              >
                <Trash2 className="h-3.5 w-3.5" />
                删除
              </ConfirmButton>
            </>
          )}
        </div>
      </div>

      {/* Scrollable Detail Content */}
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 sm:p-5">
        {/* Hero Media + Live Progress */}
        <div className="flex flex-col gap-4 rounded-2xl border border-border/80 bg-secondary/25 p-4 sm:flex-row">
          <VideoThumb
            url={task.thumbnail_url}
            alt={task.review_title || task.original_title || ""}
            size="full"
            className="w-full sm:w-52"
          >
            {isPipeline && (
              <span className="num-tabular absolute bottom-1.5 right-1.5 rounded-md bg-black/75 px-1.5 py-0.5 text-xs font-semibold text-white">
                {pct}%
              </span>
            )}
          </VideoThumb>

          <div className="flex min-w-0 flex-1 flex-col justify-between gap-3">
            <div className="space-y-1">
              <h3 className="break-words text-base font-bold leading-snug text-foreground">
                {task.review_title || task.original_title || task.url}
              </h3>
              {task.review_title &&
                task.original_title &&
                task.review_title !== task.original_title && (
                  <p className="text-xs text-muted-foreground">
                    原标题：{task.original_title}
                  </p>
                )}
            </div>

            {isPipeline ? (
              <div className="space-y-2 rounded-xl border border-border/75 bg-card p-3">
                <div className="flex items-center justify-between gap-2 text-xs">
                  <span className="truncate font-medium text-foreground">
                    {progressMessage}
                  </span>
                  <span className="num-tabular shrink-0 font-mono font-bold text-cyan">
                    {pct}%
                  </span>
                </div>
                <div className="relative h-2 w-full overflow-hidden rounded-full bg-secondary">
                  <div
                    className={cn(
                      "relative h-full overflow-hidden rounded-full transition-all duration-300",
                      isBuffered
                        ? "bg-emerald-500"
                        : isUploading
                        ? "bg-[#00AEEC]"
                        : isRewriting
                        ? "bg-gradient-to-r from-[#FB7299] to-[#00AEEC]"
                        : "bg-gradient-to-r from-[#00AEEC] to-[#FB7299]"
                    )}
                    style={{
                      width: `${Math.max(isRewriting ? 35 : 0, Math.min(100, pct))}%`,
                    }}
                  >
                    {!isBuffered && (
                      <span className="animate-bili-shimmer absolute inset-y-0 w-1/2 bg-gradient-to-r from-transparent via-white/40 to-transparent" />
                    )}
                  </div>
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                <span className="inline-flex items-center gap-1 rounded-lg bg-card px-2.5 py-1 border border-border/70">
                  <Clock className="h-3.5 w-3.5" />
                  入队时间：{task.created_at?.replace("T", " ").slice(0, 19) || "-"}
                </span>
                {task.next_retry_at && (
                  <span className="num-tabular inline-flex items-center gap-1 rounded-lg bg-amber-500/10 px-2.5 py-1 font-medium text-amber-700 dark:text-amber-300">
                    下次重试：{task.next_retry_at.replace("T", " ")}
                  </span>
                )}
              </div>
            )}
          </div>
        </div>

        {/* 4-Stage Progress Stepper */}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {stages.map((st) => {
            const Icon = st.icon;
            const done = stepIndex > st.id || (st.id === 3 && isPreDownloaded);
            const active = stepIndex === st.id;
            return (
              <div
                key={st.id}
                className={cn(
                  "flex items-center gap-2 rounded-xl border px-3 py-2 text-xs transition-colors",
                  active
                    ? "border-cyan/45 bg-cyan/[0.08] font-semibold text-[#0086B8] dark:text-[#6CD3FA]"
                    : done
                    ? "border-emerald-500/30 bg-emerald-500/[0.06] text-emerald-700 dark:text-emerald-400"
                    : "border-border/70 bg-background/50 text-muted-foreground"
                )}
              >
                {done && !active ? (
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                ) : (
                  <Icon className={cn("h-3.5 w-3.5 shrink-0", active && "animate-pulse")} />
                )}
                <span className="truncate">{st.label}</span>
              </div>
            );
          })}
        </div>

        {/* Error Box if present */}
        {task.error && (
          <div className="flex items-start gap-2.5 rounded-xl border border-red-500/25 bg-red-500/8 p-3 text-xs text-red-700 dark:text-red-300">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="min-w-0 space-y-0.5">
              <div className="font-semibold">
                最近异常（已重试 {task.retry_count} 次）
              </div>
              <div className="break-words leading-relaxed">{task.error}</div>
            </div>
          </div>
        )}

        {/* Approved / AI Metadata Card */}
        {(task.review_title || task.review_description || (task.review_tags?.length ?? 0) > 0) && (
          <div className="space-y-2.5 rounded-2xl border border-border/80 bg-card p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold text-foreground">
                投稿稿件信息
              </span>
              {categoryDisplay && (
                <Badge variant="cyan" className="text-[11px]">
                  {categoryDisplay.groupLabel} / {categoryDisplay.leafName} ({task.review_tid})
                </Badge>
              )}
            </div>

            {task.review_tags && task.review_tags.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {task.review_tags.map((tag, i) => (
                  <span
                    key={`${tag}-${i}`}
                    className="inline-flex items-center gap-0.5 rounded-lg bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary"
                  >
                    <Hash className="h-2.5 w-2.5 opacity-70" />
                    {tag}
                  </span>
                ))}
              </div>
            )}

            {task.review_description && (
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border/65 bg-secondary/30 p-3 font-sans text-xs leading-relaxed text-foreground/90">
                {task.review_description}
              </pre>
            )}
          </div>
        )}

        {/* Original YouTube Info Card */}
        {(task.original_description || (task.original_tags?.length ?? 0) > 0) && (
          <div className="space-y-2 rounded-2xl border border-border/75 bg-secondary/25 p-4">
            <div className="text-xs font-semibold text-muted-foreground">
              YouTube 原始信息
            </div>
            {task.original_description && (
              <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border/65 bg-card p-3 font-sans text-xs leading-relaxed text-foreground/85">
                {task.original_description}
              </pre>
            )}
            {task.original_tags && task.original_tags.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {task.original_tags.slice(0, 16).map((tag, i) => (
                  <span
                    key={`${tag}-${i}`}
                    className="rounded-md border border-border/70 bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground"
                  >
                    {tag}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
