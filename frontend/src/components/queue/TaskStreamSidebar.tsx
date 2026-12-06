import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowUpToLine,
  Check,
  ChevronDown,
  ChevronRight,
  Download,
  ListVideo,
  Radio,
  Search,
  Sparkles,
  Trash2,
  UserCheck,
  X,
} from "lucide-react";
import { toast } from "sonner";
import type { QueueFilter } from "@/components/queue/WorkbenchTopBar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmButton } from "@/components/ui/confirm-button";
import { Switch } from "@/components/ui/switch";
import { VideoThumb } from "@/components/ui/VideoThumb";
import { api } from "@/lib/api";
import { STATUS_META } from "@/lib/constants";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { TaskItem } from "@/types/api";

interface TaskStreamSidebarProps {
  reviewTasks: TaskItem[];
  pipelineTasks: TaskItem[];
  waitingTasks: TaskItem[];
  filter: QueueFilter;
  onFilterChange: (filter: QueueFilter) => void;
  selectedTaskId: number | null;
  onSelectTask: (task: TaskItem) => void;
}

const ReviewTaskRow = memo(function ReviewTaskRow({
  task,
  idx,
  isSelected,
  onSelect,
}: {
  task: TaskItem;
  idx: number;
  isSelected: boolean;
  onSelect: (task: TaskItem) => void;
}) {
  const hasDraft = useAppStore((s) => Boolean(s.reviewDrafts[task.id]?.dirty));
  const timerRemaining = useAppStore((s) => {
    const rv = s.worker.review;
    const active =
      !s.worker.paused &&
      !rv.countdown_paused &&
      !rv.waiting_downstream &&
      rv.remaining !== null &&
      rv.remaining !== undefined &&
      (rv.task_id === null || rv.task_id === undefined || Number(rv.task_id) === Number(task.id));
    return active ? rv.remaining : null;
  });

  return (
    <button
      type="button"
      onClick={() => onSelect(task)}
      className={cn(
        "content-auto-row group relative flex w-full items-center gap-2.5 rounded-xl border p-2 text-left transition-colors cursor-pointer",
        isSelected
          ? "border-primary/60 bg-primary/[0.08] shadow-2xs ring-1 ring-primary/20"
          : "border-transparent bg-background/55 hover:border-primary/30 hover:bg-card"
      )}
    >
      {isSelected && (
        <span className="absolute inset-y-2 left-0 w-1 rounded-r-full bg-primary" />
      )}

      <VideoThumb
        url={task.thumbnail_url}
        alt=""
        className="w-16 rounded-lg"
        iconClassName="h-3.5 w-3.5"
      >
        <span className="num-tabular absolute left-1 top-1 rounded bg-primary/90 px-1 py-0 text-[9px] font-bold text-white">
          #{idx + 1}
        </span>
      </VideoThumb>

      <div className="min-w-0 flex-1 space-y-1">
        <div className="line-clamp-1 break-all text-xs font-semibold text-foreground">
          {task.review_title || task.original_title || task.url}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
          <Badge variant="pink" dot className="px-1.5 py-0 text-[10px]">
            待审
          </Badge>
          {timerRemaining !== null && (
            <span className="num-tabular font-semibold text-amber-600 dark:text-amber-400">
              {timerRemaining}s
            </span>
          )}
          {hasDraft && (
            <span className="rounded bg-cyan/15 px-1 py-0 font-medium text-[#0086B8] dark:text-[#6CD3FA]">
              草稿
            </span>
          )}
          <span className="num-tabular ml-auto font-mono text-muted-foreground">
            #{task.id}
          </span>
        </div>
      </div>
    </button>
  );
});

const PipelineTaskRow = memo(function PipelineTaskRow({
  task,
  isSelected,
  onSelect,
  onCancel,
}: {
  task: TaskItem;
  isSelected: boolean;
  onSelect: (task: TaskItem) => void;
  onCancel: (id: number) => Promise<void>;
}) {
  const isBuffered = task.status === "ready_to_upload";
  const isUploading = task.status === "uploading";
  const isRewriting = task.status === "rewriting" || task.status === "extracting";

  const pct = useAppStore((s) => {
    if (isBuffered) return 100;
    const byTask = s.worker.progress_by_task?.[String(task.id)];
    if (byTask) return byTask.percent ?? 0;
    if (s.worker.progress?.task_id === task.id) return s.worker.progress.percent ?? 0;
    return 0;
  });

  const meta = STATUS_META[task.status] ?? {
    label: task.status,
    variant: "muted" as const,
  };

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onSelect(task)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(task);
        }
      }}
      className={cn(
        "content-auto-row group relative flex w-full items-center gap-2.5 rounded-xl border p-2 text-left transition-colors cursor-pointer",
        isSelected
          ? "border-cyan/60 bg-cyan/[0.08] shadow-2xs ring-1 ring-cyan/20"
          : "border-transparent bg-background/55 hover:border-cyan/35 hover:bg-card"
      )}
    >
      {isSelected && (
        <span className="absolute inset-y-2 left-0 w-1 rounded-r-full bg-cyan" />
      )}

      <VideoThumb
        url={task.thumbnail_url}
        alt=""
        className="w-16 rounded-lg"
        iconClassName="h-3.5 w-3.5"
      >
        <span className="num-tabular absolute bottom-0.5 right-0.5 rounded bg-black/75 px-1 py-0 text-[9px] font-semibold text-white">
          {pct}%
        </span>
      </VideoThumb>

      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex items-center justify-between gap-1">
          <span className="line-clamp-1 break-all text-xs font-medium text-foreground">
            {task.review_title || task.original_title || task.url}
          </span>
          <div
            onClick={(e) => e.stopPropagation()}
            className="shrink-0 opacity-70 transition-opacity group-hover:opacity-100"
          >
            <ConfirmButton
              size="xs"
              variant="ghost"
              confirmLabel="取消?"
              onConfirm={() => onCancel(task.id)}
              className="h-5 px-1.5 text-[10px] text-muted-foreground hover:text-destructive"
            >
              取消
            </ConfirmButton>
          </div>
        </div>

        {/* Slim 4px progress bar */}
        <div className="relative h-1 w-full overflow-hidden rounded-full bg-secondary">
          <div
            className={cn(
              "relative h-full overflow-hidden rounded-full transition-[width] duration-300",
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

        <div className="flex items-center justify-between gap-1.5 text-[10px] text-muted-foreground">
          <Badge
            variant={meta.variant}
            dot
            pulse={!isBuffered}
            className="px-1.5 py-0 text-[10px]"
          >
            {meta.label}
          </Badge>
          <span className="num-tabular truncate font-mono">
            {isBuffered ? "已就绪" : `${pct}%`} · #{task.id}
          </span>
        </div>
      </div>
    </div>
  );
});

const WaitingTaskRow = memo(function WaitingTaskRow({
  task,
  isSelected,
  isBusy,
  onSelect,
  onPredownload,
  onCancelPredownload,
  onPin,
  onDelete,
}: {
  task: TaskItem;
  isSelected: boolean;
  isBusy: boolean;
  onSelect: (task: TaskItem) => void;
  onPredownload: (id: number) => Promise<void>;
  onCancelPredownload: (id: number) => Promise<void>;
  onPin: (id: number) => Promise<void>;
  onDelete: (id: number) => Promise<void>;
}) {
  const isQueued = useAppStore((s) =>
    Boolean(s.worker.predownload_queue?.includes(task.id))
  );
  const meta = STATUS_META[task.status] ?? {
    label: task.status,
    variant: "muted" as const,
  };
  const isPreDownloaded = Boolean(task.video_path);

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onSelect(task)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(task);
        }
      }}
      className={cn(
        "content-auto-row group relative flex w-full items-center gap-2 rounded-xl border px-2 py-1.5 text-left transition-colors cursor-pointer",
        isSelected
          ? "border-primary/45 bg-secondary/80 shadow-2xs"
          : "border-transparent bg-background/45 hover:border-border hover:bg-card"
      )}
    >
      {isSelected && (
        <span className="absolute inset-y-2 left-0 w-1 rounded-r-full bg-primary/80" />
      )}

      <VideoThumb
        url={task.thumbnail_url}
        alt=""
        className="w-14 rounded-lg"
        iconClassName="h-3 w-3"
      />

      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="line-clamp-1 break-all text-xs font-medium text-foreground">
          {task.review_title || task.original_title || task.url}
        </div>
        <div className="flex flex-wrap items-center gap-1 text-[10px] text-muted-foreground">
          <Badge variant={meta.variant} className="px-1.5 py-0 text-[10px]">
            {meta.label}
          </Badge>
          {isPreDownloaded && (
            <Badge variant="ok" className="px-1.5 py-0 text-[10px]">
              已预下
            </Badge>
          )}
          {!isPreDownloaded && isQueued && (
            <Badge variant="cyan" className="px-1.5 py-0 text-[10px]">
              预下排队
            </Badge>
          )}
          {task.error && (
            <span
              title={task.error}
              className="inline-flex items-center gap-0.5 text-red-500"
            >
              <AlertCircle className="h-3 w-3" />
              重试
            </span>
          )}
          <span className="num-tabular font-mono opacity-75">#{task.id}</span>
        </div>
      </div>

      {/* Compact Hover / Active Quick Actions */}
      <div
        onClick={(e) => e.stopPropagation()}
        className={cn(
          "flex shrink-0 items-center gap-0.5 transition-opacity",
          isSelected || isQueued ? "opacity-100" : "opacity-65 group-hover:opacity-100"
        )}
      >
        {!isPreDownloaded &&
          (isQueued ? (
            <Button
              size="xs"
              variant="softCyan"
              disabled={isBusy}
              onClick={() => onCancelPredownload(task.id)}
              title="取消预下载排队"
              className="h-6 w-6 px-0"
            >
              <Check className="h-3 w-3" />
            </Button>
          ) : (
            <Button
              size="xs"
              variant="ghost"
              disabled={isBusy}
              onClick={() => onPredownload(task.id)}
              title="立即预下载该视频"
              className="h-6 w-6 px-0 text-muted-foreground hover:text-cyan"
            >
              <Download className="h-3 w-3" />
            </Button>
          ))}
        <Button
          size="xs"
          variant="ghost"
          onClick={() => onPin(task.id)}
          title="置顶任务"
          className="h-6 w-6 px-0 text-muted-foreground hover:text-foreground"
        >
          <ArrowUpToLine className="h-3 w-3" />
        </Button>
        <ConfirmButton
          size="xs"
          variant="ghost"
          confirmLabel="删?"
          onConfirm={() => onDelete(task.id)}
          title="删除任务"
          className="h-6 px-1 text-muted-foreground hover:text-destructive"
        >
          <Trash2 className="h-3 w-3" />
        </ConfirmButton>
      </div>
    </div>
  );
});

const WAITING_PAGE_STEP = 60;

export const TaskStreamSidebar = memo(function TaskStreamSidebar({
  reviewTasks,
  pipelineTasks,
  waitingTasks,
  filter,
  onFilterChange,
  selectedTaskId,
  onSelectTask,
}: TaskStreamSidebarProps) {
  const autoPredownload = useAppStore((s) => s.settings?.auto_predownload ?? true);
  const hasSettings = useAppStore((s) => Boolean(s.settings));
  const setSettings = useAppStore((s) => s.setSettings);
  const setWorker = useAppStore((s) => s.setWorker);
  const loadState = useAppStore((s) => s.loadState);

  const [query, setQuery] = useState("");
  const [togglingAuto, setTogglingAuto] = useState(false);
  const [busyTaskId, setBusyTaskId] = useState<number | null>(null);
  const [waitingRenderLimit, setWaitingRenderLimit] = useState(WAITING_PAGE_STEP);
  const waitingSentinelRef = useRef<HTMLDivElement>(null);
  const [collapsed, setCollapsed] = useState<Record<"review" | "pipeline" | "waiting", boolean>>({
    review: false,
    pipeline: false,
    waiting: false,
  });

  const totalCount = reviewTasks.length + pipelineTasks.length + waitingTasks.length;
  const pendingOnlyCount = useMemo(
    () => waitingTasks.reduce((acc, t) => acc + (t.status === "pending" ? 1 : 0), 0),
    [waitingTasks]
  );

  const q = query.trim().toLowerCase();

  const matchesQuery = useMemo(() => {
    return (t: TaskItem) => {
      if (!q) return true;
      return (
        (t.review_title || "").toLowerCase().includes(q) ||
        (t.original_title || "").toLowerCase().includes(q) ||
        (t.video_id || "").toLowerCase().includes(q) ||
        String(t.id).includes(q)
      );
    };
  }, [q]);

  const filteredReview = useMemo(
    () => (filter === "all" || filter === "review" ? reviewTasks.filter(matchesQuery) : []),
    [filter, reviewTasks, matchesQuery]
  );
  const filteredPipeline = useMemo(
    () => (filter === "all" || filter === "pipeline" ? pipelineTasks.filter(matchesQuery) : []),
    [filter, pipelineTasks, matchesQuery]
  );
  const filteredWaiting = useMemo(
    () => (filter === "all" || filter === "waiting" ? waitingTasks.filter(matchesQuery) : []),
    [filter, waitingTasks, matchesQuery]
  );

  // Reset progressive render window when filter or query changes
  useEffect(() => {
    setWaitingRenderLimit(WAITING_PAGE_STEP);
  }, [filter, q]);

  const displayedWaiting = useMemo(
    () =>
      filteredWaiting.length > waitingRenderLimit
        ? filteredWaiting.slice(0, waitingRenderLimit)
        : filteredWaiting,
    [filteredWaiting, waitingRenderLimit]
  );
  const remainingWaitingCount = Math.max(0, filteredWaiting.length - displayedWaiting.length);

  // Auto-expand waiting slice when scrolling near the bottom sentinel
  useEffect(() => {
    if (remainingWaitingCount <= 0 || (collapsed.waiting && filter === "all")) return;
    const node = waitingSentinelRef.current;
    if (!node || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setWaitingRenderLimit((prev) => prev + WAITING_PAGE_STEP);
        }
      },
      { rootMargin: "180px" }
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [remainingWaitingCount, collapsed.waiting, filter]);

  const visibleCount =
    filteredReview.length + filteredPipeline.length + filteredWaiting.length;

  const handleToggleAutoPredownload = useCallback(
    async (checked: boolean) => {
      if (togglingAuto) return;
      setTogglingAuto(true);
      try {
        const updated = await api.putSettings({ auto_predownload: checked });
        setSettings(updated);
        toast.success(
          checked
            ? "已开启自动预下载（上传/冷却期间自动提前缓冲下一条）"
            : "已关闭自动预下载（可按需对单条任务手动点预下载）"
        );
        await loadState();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "切换自动预下载失败");
      } finally {
        setTogglingAuto(false);
      }
    },
    [togglingAuto, setSettings, loadState]
  );

  const handlePredownload = useCallback(
    async (id: number) => {
      setBusyTaskId((prev) => (prev !== null ? prev : id));
      try {
        const res = await api.predownloadTask(id);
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
        setBusyTaskId(null);
      }
    },
    [setWorker, loadState]
  );

  const handleCancelPredownload = useCallback(
    async (id: number) => {
      setBusyTaskId((prev) => (prev !== null ? prev : id));
      try {
        const res = await api.cancelPredownloadTask(id);
        if (res.worker) setWorker(res.worker);
        toast.info("已取消该任务的预下载排队");
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "取消预下载排队失败");
      } finally {
        setBusyTaskId(null);
      }
    },
    [setWorker]
  );

  const handlePin = useCallback(
    async (id: number) => {
      try {
        await api.pinTask(id);
        toast.success("已置顶该任务");
        await loadState();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "置顶失败");
      }
    },
    [loadState]
  );

  const handleDelete = useCallback(
    async (id: number) => {
      try {
        await api.deleteTask(id);
        toast.info("已删除任务");
        await loadState();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "删除失败");
      }
    },
    [loadState]
  );

  const handleCancelPipeline = useCallback(
    async (id: number) => {
      try {
        await api.cancelTask(id);
        toast.info("已发送取消请求");
        await loadState();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "取消失败");
      }
    },
    [loadState]
  );

  const handleClearPending = useCallback(async () => {
    try {
      const res = await api.clearPending();
      toast.success(`已清空 ${res.removed} 条待处理任务`);
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "清空失败");
    }
  }, [loadState]);

  const toggleGroup = (key: "review" | "pipeline" | "waiting") => {
    setCollapsed((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const tabs: Array<{ id: QueueFilter; label: string; count: number; highlight?: boolean }> = [
    { id: "all", label: "全部", count: totalCount },
    { id: "review", label: "待审", count: reviewTasks.length, highlight: reviewTasks.length > 0 },
    { id: "pipeline", label: "执行", count: pipelineTasks.length },
    { id: "waiting", label: "排队", count: waitingTasks.length },
  ];

  return (
    <aside className="editorial-card flex min-h-0 w-full flex-col overflow-hidden rounded-2xl border border-border/90 bg-card lg:w-[355px] xl:w-[390px] lg:shrink-0">
      {/* Top Filter Tabs */}
      <div className="shrink-0 space-y-2 border-b border-border/75 p-2.5">
        <div className="grid grid-cols-4 gap-1 rounded-xl bg-secondary/70 p-1">
          {tabs.map((tab) => {
            const active = filter === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => onFilterChange(tab.id)}
                className={cn(
                  "relative flex items-center justify-center gap-1 rounded-lg px-1.5 py-1.5 text-xs font-medium transition-colors cursor-pointer",
                  active
                    ? "bg-card text-foreground shadow-2xs"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                {tab.highlight && (
                  <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" />
                )}
                <span>{tab.label}</span>
                <span
                  className={cn(
                    "num-tabular text-[11px]",
                    active
                      ? tab.highlight
                        ? "font-bold text-primary"
                        : "font-semibold text-foreground"
                      : "text-muted-foreground/80"
                  )}
                >
                  {tab.count}
                </span>
              </button>
            );
          })}
        </div>

        {/* Search + Auto-predownload + Clear pending */}
        <div className="flex items-center gap-1.5">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground/75" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="筛选队列标题 / ID..."
              className="h-7 w-full rounded-lg border border-border/80 bg-background/70 pl-7.5 pr-6 text-xs text-foreground placeholder:text-muted-foreground/70 focus:border-primary/60 focus:bg-card focus:outline-none"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery("")}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer"
                aria-label="清空筛选"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          <label
            className="inline-flex h-7 shrink-0 cursor-pointer items-center gap-1.5 rounded-lg border border-border/80 bg-background/70 px-2 text-[11px] text-muted-foreground transition-colors hover:border-cyan/40"
            title={
              autoPredownload
                ? "自动预下载已开启：上传或冷却期间自动提前缓冲 1 个已审核视频"
                : "自动预下载已关闭：仅在上传空闲且冷却结束后下载，也可手动点预下载"
            }
          >
            <Download className="h-3 w-3 text-cyan" />
            <span className="select-none text-foreground/85">预下</span>
            <Switch
              checked={autoPredownload}
              disabled={togglingAuto || !hasSettings}
              onCheckedChange={handleToggleAutoPredownload}
              aria-label="切换自动预下载"
              className="scale-90"
            />
          </label>

          {pendingOnlyCount > 0 && (
            <ConfirmButton
              size="xs"
              variant="ghost"
              confirmLabel={`清空${pendingOnlyCount}条?`}
              onConfirm={handleClearPending}
              title="清空所有等待预处理任务"
              className="h-7 shrink-0 px-2 text-[11px] text-muted-foreground hover:text-destructive"
            >
              清空
            </ConfirmButton>
          )}
        </div>
      </div>

      {/* Scrollable Unified Task Stream */}
      <div className="min-h-0 flex-1 overflow-y-auto p-2 space-y-2.5 max-h-[420px] lg:max-h-none">
        {visibleCount === 0 ? (
          <div className="flex h-full min-h-[180px] flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border/75 bg-secondary/20 px-4 py-8 text-center">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-[#FB7299]/16 to-[#00AEEC]/16 text-primary">
              <Sparkles className="h-4 w-4" />
            </span>
            <p className="text-xs font-semibold text-foreground/85">
              {q
                ? "没有匹配的队列任务"
                : totalCount === 0
                ? "当前队列为空"
                : "该分类下暂无任务"}
            </p>
            <p className="text-[11px] text-muted-foreground">
              {q
                ? "试试更换关键词或清空筛选条件"
                : totalCount === 0
                ? "在上方粘贴 YouTube 链接即可开始搬运"
                : "可切换上方分类查看其他阶段任务"}
            </p>
          </div>
        ) : (
          <>
            {/* Group 1: Awaiting Review */}
            {filteredReview.length > 0 && (
              <section className="space-y-1">
                {filter === "all" && (
                  <button
                    type="button"
                    onClick={() => toggleGroup("review")}
                    className="flex w-full items-center justify-between rounded-lg px-2 py-1 text-[11px] font-semibold text-primary hover:bg-primary/[0.06] cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      {collapsed.review ? (
                        <ChevronRight className="h-3.5 w-3.5" />
                      ) : (
                        <ChevronDown className="h-3.5 w-3.5" />
                      )}
                      <UserCheck className="h-3.5 w-3.5" />
                      <span>待人工审核</span>
                    </span>
                    <span className="num-tabular rounded-full bg-primary/14 px-1.5 py-0 text-[10px] font-bold">
                      {filteredReview.length}
                    </span>
                  </button>
                )}

                {(!collapsed.review || filter !== "all") && (
                  <div className="space-y-1">
                    {filteredReview.map((task, idx) => (
                      <ReviewTaskRow
                        key={task.id}
                        task={task}
                        idx={idx}
                        isSelected={selectedTaskId === task.id}
                        onSelect={onSelectTask}
                      />
                    ))}
                  </div>
                )}
              </section>
            )}

            {/* Group 2: Active Pipeline Tasks */}
            {filteredPipeline.length > 0 && (
              <section className="space-y-1">
                {filter === "all" && (
                  <button
                    type="button"
                    onClick={() => toggleGroup("pipeline")}
                    className="flex w-full items-center justify-between rounded-lg px-2 py-1 text-[11px] font-semibold text-[#0086B8] dark:text-[#6CD3FA] hover:bg-cyan/[0.06] cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      {collapsed.pipeline ? (
                        <ChevronRight className="h-3.5 w-3.5" />
                      ) : (
                        <ChevronDown className="h-3.5 w-3.5" />
                      )}
                      <Radio className="h-3.5 w-3.5" />
                      <span>活跃执行通道</span>
                    </span>
                    <span className="num-tabular rounded-full bg-cyan/15 px-1.5 py-0 text-[10px] font-bold">
                      {filteredPipeline.length}
                    </span>
                  </button>
                )}

                {(!collapsed.pipeline || filter !== "all") && (
                  <div className="space-y-1">
                    {filteredPipeline.map((task) => (
                      <PipelineTaskRow
                        key={task.id}
                        task={task}
                        isSelected={selectedTaskId === task.id}
                        onSelect={onSelectTask}
                        onCancel={handleCancelPipeline}
                      />
                    ))}
                  </div>
                )}
              </section>
            )}

            {/* Group 3: Waiting Queue */}
            {filteredWaiting.length > 0 && (
              <section className="space-y-1">
                {filter === "all" && (
                  <button
                    type="button"
                    onClick={() => toggleGroup("waiting")}
                    className="flex w-full items-center justify-between rounded-lg px-2 py-1 text-[11px] font-semibold text-muted-foreground hover:bg-secondary/70 hover:text-foreground cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      {collapsed.waiting ? (
                        <ChevronRight className="h-3.5 w-3.5" />
                      ) : (
                        <ChevronDown className="h-3.5 w-3.5" />
                      )}
                      <ListVideo className="h-3.5 w-3.5" />
                      <span>待处理队列</span>
                    </span>
                    <span className="num-tabular rounded-full bg-secondary px-1.5 py-0 text-[10px] font-bold">
                      {filteredWaiting.length}
                    </span>
                  </button>
                )}

                {(!collapsed.waiting || filter !== "all") && (
                  <div className="space-y-1">
                    {displayedWaiting.map((task) => (
                      <WaitingTaskRow
                        key={task.id}
                        task={task}
                        isSelected={selectedTaskId === task.id}
                        isBusy={busyTaskId === task.id}
                        onSelect={onSelectTask}
                        onPredownload={handlePredownload}
                        onCancelPredownload={handleCancelPredownload}
                        onPin={handlePin}
                        onDelete={handleDelete}
                      />
                    ))}
                    {remainingWaitingCount > 0 && (
                      <div
                        ref={waitingSentinelRef}
                        className="flex items-center justify-center gap-2 py-2 text-[11px] text-muted-foreground"
                      >
                        <button
                          type="button"
                          onClick={() =>
                            setWaitingRenderLimit((prev) => prev + WAITING_PAGE_STEP)
                          }
                          className="rounded-lg border border-border/80 bg-background/70 px-2.5 py-1 hover:bg-card hover:text-foreground cursor-pointer"
                        >
                          加载更多（剩余 {remainingWaitingCount} 条）
                        </button>
                        <button
                          type="button"
                          onClick={() => setWaitingRenderLimit(filteredWaiting.length)}
                          className="text-primary hover:underline cursor-pointer"
                        >
                          全部展开
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </section>
            )}
          </>
        )}
      </div>
    </aside>
  );
});
