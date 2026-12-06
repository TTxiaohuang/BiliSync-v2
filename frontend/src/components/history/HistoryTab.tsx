import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Archive,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  LayoutGrid,
  List,
  Loader2,
  RotateCcw,
  Search,
  SkipForward,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { HistoryDetailSheet } from "@/components/history/HistoryDetailSheet";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmButton } from "@/components/ui/confirm-button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { VideoThumb } from "@/components/ui/VideoThumb";
import { api } from "@/lib/api";
import { STATUS_META } from "@/lib/constants";
import { cn, safeHref } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { HistoryStatusFilter, TaskItem } from "@/types/api";

const PAGE_SIZE_OPTIONS = [12, 24, 48, 96] as const;

function buildPageNumbers(current: number, totalPages: number): Array<number | "..."> {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const pages: Array<number | "..."> = [1];
  let start = Math.max(2, current - 1);
  let end = Math.min(totalPages - 1, current + 1);
  if (current <= 3) {
    start = 2;
    end = 4;
  } else if (current >= totalPages - 2) {
    start = totalPages - 3;
    end = totalPages - 1;
  }
  if (start > 2) pages.push("...");
  for (let p = start; p <= end; p++) pages.push(p);
  if (end < totalPages - 1) pages.push("...");
  pages.push(totalPages);
  return pages;
}

const HistoryGridCard = memo(function HistoryGridCard({
  task,
  isCopied,
  onOpenDetail,
  onCopyBvid,
  onRetry,
  onDelete,
  onRequestDeleteDone,
}: {
  task: TaskItem;
  isCopied: boolean;
  onOpenDetail: (task: TaskItem) => void;
  onCopyBvid: (e: React.MouseEvent, task: TaskItem) => void;
  onRetry: (task: TaskItem, reReview: boolean) => Promise<void>;
  onDelete: (task: TaskItem) => Promise<void>;
  onRequestDeleteDone: (task: TaskItem) => void;
}) {
  const meta = STATUS_META[task.status] ?? {
    label: task.status,
    variant: "muted" as const,
  };
  const canRetry = task.status === "failed" || task.status === "skipped";

  return (
    <div
      onClick={() => onOpenDetail(task)}
      className="content-auto-card editorial-card-interactive group flex flex-col overflow-hidden rounded-2xl border border-border/85 bg-card cursor-pointer hover:border-primary/45"
    >
      <VideoThumb
        url={task.thumbnail_url}
        alt={task.review_title || task.original_title || ""}
        className="w-full rounded-none border-0"
      >
        <div className="absolute left-2.5 top-2.5">
          <Badge variant={meta.variant} dot className="bg-card/95 shadow-xs">
            {meta.label}
          </Badge>
        </div>
        {task.bvid && (
          <button
            type="button"
            onClick={(e) => onCopyBvid(e, task)}
            title="点击复制 BV 号"
            className="num-tabular absolute bottom-2 right-2 inline-flex items-center gap-1 rounded-lg bg-black/75 px-2 py-0.5 font-mono text-[10px] font-medium text-white transition-colors hover:bg-primary cursor-pointer"
          >
            {isCopied ? <Check className="h-2.5 w-2.5" /> : <Copy className="h-2.5 w-2.5" />}
            {task.bvid}
          </button>
        )}
      </VideoThumb>

      <div className="flex flex-1 flex-col justify-between gap-3 p-3.5">
        <div className="space-y-1.5">
          <h3 className="line-clamp-2 break-words text-sm font-semibold leading-snug text-foreground group-hover:text-primary transition-colors">
            {task.review_title || task.original_title || task.url}
          </h3>
          <div className="num-tabular text-[11px] text-muted-foreground">
            {(task.finished_at || task.updated_at || "").replace("T", " ")}
          </div>
          {task.error && (
            <p className="line-clamp-2 rounded-lg bg-red-500/8 px-2 py-1 text-[11px] text-red-600 dark:text-red-400">
              {task.error}
            </p>
          )}
        </div>

        <div
          className="flex items-center justify-between gap-1.5 border-t border-border/60 pt-2.5"
          onClick={(e) => e.stopPropagation()}
        >
          <div className="flex items-center gap-1.5">
            {task.bvid ? (
              <a
                href={`https://www.bilibili.com/video/${encodeURIComponent(task.bvid)}`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs font-medium text-cyan hover:underline"
              >
                B 站直达
                <ExternalLink className="h-3 w-3" />
              </a>
            ) : (
              <a
                href={safeHref(task.url)}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-cyan"
              >
                原视频
                <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>

          <div className="flex items-center gap-1">
            {canRetry && (
              <Button size="xs" variant="softPink" onClick={() => onRetry(task, false)}>
                <RotateCcw className="h-3 w-3" />
                重试
              </Button>
            )}
            {task.status === "done" ? (
              <Button
                size="xs"
                variant="ghost"
                onClick={() => onRequestDeleteDone(task)}
                title="删除记录"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </Button>
            ) : (
              <ConfirmButton
                size="xs"
                variant="ghost"
                confirmLabel="删?"
                onConfirm={() => onDelete(task)}
                title="删除记录"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </ConfirmButton>
            )}
          </div>
        </div>
      </div>
    </div>
  );
});

const HistoryListRow = memo(function HistoryListRow({
  task,
  onOpenDetail,
  onRetry,
  onDelete,
  onRequestDeleteDone,
}: {
  task: TaskItem;
  onOpenDetail: (task: TaskItem) => void;
  onRetry: (task: TaskItem, reReview: boolean) => Promise<void>;
  onDelete: (task: TaskItem) => Promise<void>;
  onRequestDeleteDone: (task: TaskItem) => void;
}) {
  const meta = STATUS_META[task.status] ?? {
    label: task.status,
    variant: "muted" as const,
  };
  const canRetry = task.status === "failed" || task.status === "skipped";
  const isDone = task.status === "done";

  return (
    <div
      onClick={() => onOpenDetail(task)}
      className="content-auto-row group flex flex-col justify-between gap-3 rounded-2xl border border-border/80 bg-background/55 p-3 transition-colors hover:border-primary/40 hover:bg-card sm:flex-row sm:items-center cursor-pointer"
    >
      <div className="flex min-w-0 flex-1 items-start gap-3">
        <VideoThumb
          url={task.thumbnail_url}
          alt=""
          className="hidden w-24 rounded-lg sm:block"
        />
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={meta.variant} dot>
              {meta.label}
            </Badge>
            <span className="break-words text-sm font-semibold group-hover:text-primary transition-colors">
              {task.review_title || task.original_title || task.url}
            </span>
          </div>

          <div
            className="flex flex-wrap items-center gap-2.5 text-xs text-muted-foreground"
            onClick={(e) => e.stopPropagation()}
          >
            <span className="num-tabular">
              {(task.finished_at || task.updated_at || "").replace("T", " ")}
            </span>
            <span className="font-mono">{task.video_id}</span>
            {task.bvid && (
              <a
                href={`https://www.bilibili.com/video/${encodeURIComponent(task.bvid)}`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-mono font-medium text-cyan hover:underline"
              >
                {task.bvid}
                <ExternalLink className="h-3 w-3" />
              </a>
            )}
            <a
              href={safeHref(task.url)}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 hover:text-cyan"
            >
              原视频
              <ExternalLink className="h-3 w-3" />
            </a>
          </div>

          {task.error && (
            <div className="break-words rounded-lg bg-red-500/8 px-2.5 py-1 text-xs text-red-600 dark:text-red-400">
              {task.error}
            </div>
          )}
        </div>
      </div>

      <div
        className="flex shrink-0 items-center gap-1.5"
        onClick={(e) => e.stopPropagation()}
      >
        {canRetry && (
          <>
            <Button size="xs" variant="outline" onClick={() => onRetry(task, true)}>
              编辑后重试
            </Button>
            <Button size="xs" onClick={() => onRetry(task, false)}>
              <RotateCcw className="h-3.5 w-3.5" />
              重试
            </Button>
          </>
        )}
        {isDone ? (
          <Button
            size="xs"
            variant="ghost"
            onClick={() => onRequestDeleteDone(task)}
            title="删除记录"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </Button>
        ) : (
          <ConfirmButton
            size="xs"
            variant="ghost"
            confirmLabel="确认删除?"
            onConfirm={() => onDelete(task)}
          >
            <Trash2 className="h-3.5 w-3.5" />
          </ConfirmButton>
        )}
      </div>
    </div>
  );
});

export function HistoryTab() {
  const history = useAppStore((s) => s.history);
  const historyTotal = useAppStore((s) => s.historyTotal);
  const historyCounts = useAppStore((s) => s.historyCounts);
  const historyPage = useAppStore((s) => s.historyPage);
  const historyPageSize = useAppStore((s) => s.historyPageSize);
  const historyTotalPages = useAppStore((s) => s.historyTotalPages);
  const historyFilter = useAppStore((s) => s.historyFilter);
  const historyQuery = useAppStore((s) => s.historyQuery);
  const historyLoading = useAppStore((s) => s.historyLoading);
  const historyViewMode = useAppStore((s) => s.historyViewMode);
  const setHistoryFilter = useAppStore((s) => s.setHistoryFilter);
  const setHistoryQuery = useAppStore((s) => s.setHistoryQuery);
  const setHistoryPage = useAppStore((s) => s.setHistoryPage);
  const setHistoryPageSize = useAppStore((s) => s.setHistoryPageSize);
  const setHistoryViewMode = useAppStore((s) => s.setHistoryViewMode);
  const loadHistory = useAppStore((s) => s.loadHistory);
  const loadHistoryCounts = useAppStore((s) => s.loadHistoryCounts);
  const loadState = useAppStore((s) => s.loadState);
  const setActiveTab = useAppStore((s) => s.setActiveTab);

  const [detailTask, setDetailTask] = useState<TaskItem | null>(null);
  const [pendingDeleteDone, setPendingDeleteDone] = useState<TaskItem | null>(null);
  const [deletingDone, setDeletingDone] = useState(false);
  const [batchRetrying, setBatchRetrying] = useState(false);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const isFirstQueryEffect = useRef(true);

  useEffect(() => {
    if (isFirstQueryEffect.current) {
      isFirstQueryEffect.current = false;
      return;
    }
    const timer = window.setTimeout(() => {
      loadHistory(undefined, historyQuery, 1).catch(() => {});
    }, 260);
    return () => window.clearTimeout(timer);
  }, [historyQuery, loadHistory]);

  const handlePageChange = (nextPage: number) => {
    if (nextPage === historyPage || nextPage < 1 || nextPage > historyTotalPages) return;
    setHistoryPage(nextPage);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const rangeStart = historyTotal === 0 ? 0 : (historyPage - 1) * historyPageSize + 1;
  const rangeEnd = Math.min(historyPage * historyPageSize, historyTotal);
  const pageNumbers = useMemo(
    () => buildPageNumbers(historyPage, historyTotalPages),
    [historyPage, historyTotalPages]
  );

  const failedOnPage = useMemo(
    () => history.filter((t) => t.status === "failed"),
    [history]
  );

  const handleRetry = useCallback(
    async (task: TaskItem, reReview: boolean) => {
      try {
        await api.retryTask(task.id, reReview);
        toast.success(reReview ? "已重新进入审稿工作室" : "已重新加入队列");
        setDetailTask(null);
        setActiveTab("queue");
        await Promise.all([loadState(), loadHistoryCounts()]);
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "重试失败");
      }
    },
    [setActiveTab, loadState, loadHistoryCounts]
  );

  const handleBatchRetryFailed = async () => {
    if (failedOnPage.length === 0 || batchRetrying) return;
    setBatchRetrying(true);
    try {
      const res = await api.batchRetryTasks(
        failedOnPage.map((t) => t.id),
        false
      );
      toast.success(`已批量重试 ${res.retried_count} 条失败任务`);
      setActiveTab("queue");
      await Promise.all([loadState(), loadHistoryCounts()]);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "批量重试失败");
      await loadHistory().catch(() => {});
    } finally {
      setBatchRetrying(false);
    }
  };

  const handleDelete = useCallback(
    async (task: TaskItem) => {
      try {
        await api.deleteTask(task.id);
        toast.success("已删除记录");
        setDetailTask((prev) => (prev?.id === task.id ? null : prev));
        await loadHistory();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "删除失败");
      }
    },
    [loadHistory]
  );

  const confirmDeleteDone = async () => {
    if (!pendingDeleteDone) return;
    setDeletingDone(true);
    try {
      await handleDelete(pendingDeleteDone);
      setPendingDeleteDone(null);
    } finally {
      setDeletingDone(false);
    }
  };

  const handleCopyBvid = useCallback(async (e: React.MouseEvent, task: TaskItem) => {
    e.stopPropagation();
    if (!task.bvid) return;
    try {
      await navigator.clipboard.writeText(task.bvid);
      setCopiedId(task.id);
      toast.success(`已复制 ${task.bvid}`);
      window.setTimeout(() => setCopiedId((prev) => (prev === task.id ? null : prev)), 1500);
    } catch {
      toast.error("复制失败");
    }
  }, []);

  const statCards: Array<{
    filter: HistoryStatusFilter;
    label: string;
    count: number;
    icon: typeof Archive;
    accent: string;
  }> = [
    {
      filter: "",
      label: "全部归档",
      count: historyCounts.all,
      icon: Archive,
      accent: "text-primary bg-primary/12",
    },
    {
      filter: "done",
      label: "已成功投稿",
      count: historyCounts.done,
      icon: CheckCircle2,
      accent: "text-emerald-600 dark:text-emerald-400 bg-emerald-500/12",
    },
    {
      filter: "failed",
      label: "失败待处理",
      count: historyCounts.failed,
      icon: XCircle,
      accent: "text-red-600 dark:text-red-400 bg-red-500/12",
    },
    {
      filter: "skipped",
      label: "已跳过",
      count: historyCounts.skipped,
      icon: SkipForward,
      accent: "text-muted-foreground bg-secondary",
    },
  ];

  return (
    <div className="space-y-4">
      {/* Top Archive Overview Stats Strip (also acts as interactive filters) */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {statCards.map((card) => {
          const Icon = card.icon;
          const active = historyFilter === card.filter;
          return (
            <button
              key={card.filter || "all"}
              type="button"
              onClick={() => setHistoryFilter(card.filter)}
              className={cn(
                "editorial-card-interactive flex items-center justify-between gap-3 rounded-2xl border bg-card p-4 text-left cursor-pointer",
                active
                  ? "border-primary/60 ring-2 ring-primary/15"
                  : "border-border/85 hover:border-primary/35"
              )}
            >
              <div>
                <div className="text-xs font-medium text-muted-foreground">{card.label}</div>
                <div className="num-tabular mt-1 text-2xl font-bold tracking-tight text-foreground">
                  {card.count}
                </div>
              </div>
              <span className={cn("flex h-10 w-10 items-center justify-center rounded-xl", card.accent)}>
                <Icon className="h-5 w-5" />
              </span>
            </button>
          );
        })}
      </div>

      {/* Main Archive Surface */}
      <Card className="p-4 sm:p-5">
        {/* Toolbar: Search + Batch Retry + View Mode Switch */}
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <h2 className="text-[15px] font-bold tracking-tight">发布档案库</h2>
            <Badge variant="muted" className="num-tabular">
              {historyTotal} 条
            </Badge>
            {historyLoading && <Loader2 className="h-3.5 w-3.5 animate-spin text-primary" />}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {failedOnPage.length > 0 && (
              <ConfirmButton
                size="sm"
                variant="softPink"
                confirmLabel={`确认重试本页 ${failedOnPage.length} 条失败?`}
                onConfirm={handleBatchRetryFailed}
                disabled={batchRetrying}
              >
                <RotateCcw className={cn("h-3.5 w-3.5", batchRetrying && "animate-spin")} />
                批量重试失败 ({failedOnPage.length})
              </ConfirmButton>
            )}

            <div className="relative w-56 sm:w-64">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={historyQuery}
                onChange={(e) => setHistoryQuery(e.target.value)}
                placeholder="搜索标题 / BV号 / 视频ID..."
                className="h-8.5 pl-8.5 pr-7 text-xs"
              />
              {historyQuery && (
                <button
                  type="button"
                  onClick={() => setHistoryQuery("")}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer"
                  aria-label="清空搜索"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            <div className="flex items-center rounded-xl bg-secondary/80 p-1">
              <button
                type="button"
                onClick={() => setHistoryViewMode("grid")}
                title="画廊网格视图"
                className={cn(
                  "rounded-lg p-1.5 transition-colors cursor-pointer",
                  historyViewMode === "grid"
                    ? "bg-card text-primary shadow-2xs"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                <LayoutGrid className="h-4 w-4" />
              </button>
              <button
                type="button"
                onClick={() => setHistoryViewMode("list")}
                title="紧凑列表视图"
                className={cn(
                  "rounded-lg p-1.5 transition-colors cursor-pointer",
                  historyViewMode === "list"
                    ? "bg-card text-primary shadow-2xs"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                <List className="h-4 w-4" />
              </button>
            </div>
          </div>
        </div>

        {/* Content: Empty / Grid Gallery / Compact List */}
        {history.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-border/80 bg-secondary/20 py-14 text-center text-sm text-muted-foreground">
            <Archive className="h-7 w-7 opacity-45" />
            <span>{historyQuery ? "未找到匹配的发布档案" : "暂无历史归档记录"}</span>
          </div>
        ) : historyViewMode === "grid" ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
            {history.map((task) => (
              <HistoryGridCard
                key={task.id}
                task={task}
                isCopied={copiedId === task.id}
                onOpenDetail={setDetailTask}
                onCopyBvid={handleCopyBvid}
                onRetry={handleRetry}
                onDelete={handleDelete}
                onRequestDeleteDone={setPendingDeleteDone}
              />
            ))}
          </div>
        ) : (
          <div className="space-y-2">
            {history.map((task) => (
              <HistoryListRow
                key={task.id}
                task={task}
                onOpenDetail={setDetailTask}
                onRetry={handleRetry}
                onDelete={handleDelete}
                onRequestDeleteDone={setPendingDeleteDone}
              />
            ))}
          </div>
        )}

        {/* Pagination */}
        {historyTotal > 0 && (
          <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border/75 pt-4 text-xs text-muted-foreground">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="num-tabular">
                第 {rangeStart}-{rangeEnd} 条，共 {historyTotal} 条
              </span>
              <label className="inline-flex items-center gap-1.5">
                <span>每页</span>
                <select
                  value={historyPageSize}
                  onChange={(e) => setHistoryPageSize(Number(e.target.value))}
                  disabled={historyLoading}
                  aria-label="每页显示条数"
                  className="h-7 rounded-lg border border-border bg-card px-2 text-xs text-foreground focus:outline-none focus:ring-2 focus:ring-ring cursor-pointer"
                >
                  {PAGE_SIZE_OPTIONS.map((size) => (
                    <option key={size} value={size}>
                      {size} 条
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {historyTotalPages > 1 && (
              <div className="flex items-center gap-1">
                <Button
                  size="xs"
                  variant="outline"
                  disabled={historyPage <= 1 || historyLoading}
                  onClick={() => handlePageChange(historyPage - 1)}
                  aria-label="上一页"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                  上一页
                </Button>

                <div className="flex items-center gap-1">
                  {pageNumbers.map((item, idx) =>
                    item === "..." ? (
                      <span key={`ellipsis-${idx}`} className="px-1.5 text-muted-foreground">
                        …
                      </span>
                    ) : (
                      <Button
                        key={item}
                        size="xs"
                        variant={item === historyPage ? "default" : "ghost"}
                        disabled={historyLoading}
                        onClick={() => handlePageChange(item)}
                        className="num-tabular min-w-7 px-2"
                      >
                        {item}
                      </Button>
                    )
                  )}
                </div>

                <Button
                  size="xs"
                  variant="outline"
                  disabled={historyPage >= historyTotalPages || historyLoading}
                  onClick={() => handlePageChange(historyPage + 1)}
                  aria-label="下一页"
                >
                  下一页
                  <ChevronRight className="h-3.5 w-3.5" />
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>

      {/* Slide-Over Archive Detail Sheet */}
      <HistoryDetailSheet
        task={detailTask}
        onClose={() => setDetailTask(null)}
        onRetry={handleRetry}
        onRequestDelete={(t) => {
          if (t.status === "done") setPendingDeleteDone(t);
          else handleDelete(t);
        }}
      />

      {/* Done-Record Delete Protection Dialog */}
      <Dialog
        open={Boolean(pendingDeleteDone)}
        onOpenChange={(open) => {
          if (!open && !deletingDone) setPendingDeleteDone(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>确认删除已上传记录？</DialogTitle>
            <DialogDescription>
              删除「{pendingDeleteDone?.review_title || pendingDeleteDone?.original_title}」将同时移除该视频的去重记录；后续再次导入同一频道或播放列表时可能会重复投稿。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              disabled={deletingDone}
              onClick={() => setPendingDeleteDone(null)}
            >
              取消
            </Button>
            <Button
              variant="destructiveSolid"
              disabled={deletingDone}
              onClick={confirmDeleteDone}
            >
              {deletingDone ? "删除中..." : "确认删除"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
