import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bell,
  BookOpen,
  Check,
  CheckCheck,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  Keyboard,
  PauseCircle,
  PencilLine,
  RotateCcw,
  SkipForward,
  Sparkles,
  Tv,
} from "lucide-react";
import { toast } from "sonner";
import { BiliCardPreview } from "@/components/queue/BiliCardPreview";
import { CategoryCombobox, findCategoryDisplay } from "@/components/queue/CategoryCombobox";
import { TagChipInput, type TagChipInputHandle } from "@/components/queue/TagChipInput";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmButton } from "@/components/ui/confirm-button";
import { Input, Textarea } from "@/components/ui/input";
import { api } from "@/lib/api";
import { cn, safeHref, sliceByCodePoints } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { ReviewDraft, TaskItem } from "@/types/api";

interface ReviewWorkbenchProps {
  reviewTasks: TaskItem[];
  selectedTask: TaskItem;
  onSelectReviewTask: (taskId: number) => void;
}

type StudioViewMode = "edit" | "preview" | "source";

const TITLE_PREFIXES = ["【熟肉】", "【中字】", "【搬运】"] as const;

function buildInitialDraft(task: TaskItem): ReviewDraft {
  return {
    title: task.review_title || task.original_title || "",
    description: task.review_description || task.original_description || "",
    tags: task.review_tags || [],
    tid: task.review_tid || 171,
    dirty: false,
  };
}

function computeReviewCountdown(
  taskId: number,
  paused: boolean,
  rv: {
    task_id: number | null;
    remaining: number | null;
    countdown_paused: boolean;
    waiting_downstream: boolean;
  },
  timeoutTotal: number
) {
  const isCountdownTarget =
    rv.task_id === null || rv.task_id === undefined || Number(rv.task_id) === Number(taskId);

  let countdownLabel = "已锁定 · 等待手动确认";
  let countdownVariant: "warn" | "cyan" | "danger" | "muted" = "cyan";
  let beamPct = 100;
  let beamMode: "active" | "urgent" | "locked" | "paused" = "locked";

  if (paused) {
    countdownLabel = "队列已暂停 · 倒计时冻结";
    countdownVariant = "danger";
    beamMode = "paused";
  } else if (!isCountdownTarget) {
    countdownLabel = "排队审校中 · 可直接通过";
    countdownVariant = "muted";
    beamMode = "locked";
  } else if (rv.countdown_paused || rv.remaining === null || rv.remaining === undefined) {
    countdownLabel = "已锁定 · 手动确认";
    countdownVariant = "cyan";
    beamMode = "locked";
  } else if (rv.waiting_downstream) {
    countdownLabel = "下游下载中 · 暂缓放行";
    countdownVariant = "cyan";
    beamMode = "locked";
  } else {
    countdownLabel = `${rv.remaining}s 后自动放行`;
    countdownVariant = "warn";
    beamPct = Math.max(0, Math.min(100, (rv.remaining / timeoutTotal) * 100));
    beamMode = rv.remaining <= 10 ? "urgent" : "active";
  }

  return { countdownLabel, countdownVariant, beamPct, beamMode };
}

const ReviewCountdownBeam = memo(function ReviewCountdownBeam({ taskId }: { taskId: number }) {
  const paused = useAppStore((s) => s.worker.paused);
  const rv = useAppStore((s) => s.worker.review);
  const timeoutTotal = useAppStore((s) => Math.max(1, s.settings?.review_timeout_seconds || 60));
  const { beamPct, beamMode } = computeReviewCountdown(taskId, paused, rv, timeoutTotal);

  return (
    <div className="h-1 w-full shrink-0 bg-secondary">
      <div
        className={cn(
          "h-full transition-[width] duration-700 ease-linear",
          beamMode === "urgent" && "bg-gradient-to-r from-amber-500 to-red-500 animate-pulse",
          beamMode === "active" && "bg-gradient-to-r from-[#FB7299] via-amber-400 to-[#00AEEC]",
          beamMode === "locked" && "bg-gradient-to-r from-[#00AEEC]/75 to-[#FB7299]/65",
          beamMode === "paused" && "bg-red-500/60"
        )}
        style={{ width: `${beamPct}%` }}
      />
    </div>
  );
});

const ReviewCountdownControls = memo(function ReviewCountdownControls({
  taskId,
  onLock,
}: {
  taskId: number;
  onLock: (id: number) => void;
}) {
  const paused = useAppStore((s) => s.worker.paused);
  const rv = useAppStore((s) => s.worker.review);
  const timeoutTotal = useAppStore((s) => Math.max(1, s.settings?.review_timeout_seconds || 60));
  const { countdownLabel, countdownVariant, beamMode } = computeReviewCountdown(
    taskId,
    paused,
    rv,
    timeoutTotal
  );

  return (
    <>
      <Badge variant={countdownVariant} className="num-tabular text-[11px]">
        {countdownLabel}
      </Badge>

      {(beamMode === "active" || beamMode === "urgent") && (
        <Button
          size="xs"
          variant="softCyan"
          onClick={() => {
            onLock(taskId);
            toast.info("已锁定倒计时，请安心编辑后手动确认");
          }}
          className="h-7 px-2 text-[11px]"
        >
          <PauseCircle className="h-3.5 w-3.5" />
          锁定
        </Button>
      )}
    </>
  );
});

export function ReviewWorkbench({
  reviewTasks,
  selectedTask,
  onSelectReviewTask,
}: ReviewWorkbenchProps) {
  const activeTab = useAppStore((s) => s.activeTab);
  const meta = useAppStore((s) => s.meta);
  const taskDraft = useAppStore((s) => s.reviewDrafts[selectedTask.id]);
  const setReviewDraft = useAppStore((s) => s.setReviewDraft);
  const clearReviewDraft = useAppStore((s) => s.clearReviewDraft);
  const loadState = useAppStore((s) => s.loadState);

  const [submitting, setSubmitting] = useState(false);
  const [batchApproving, setBatchApproving] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [viewMode, setViewMode] = useState<StudioViewMode>("edit");
  const [notifyPerm, setNotifyPerm] = useState<NotificationPermission | "unsupported">(() =>
    typeof Notification === "undefined" ? "unsupported" : Notification.permission
  );
  const pausedSentRef = useRef<Set<number>>(new Set());
  const tagInputRef = useRef<TagChipInputHandle>(null);

  const selected = selectedTask;
  const selectedIndex = Math.max(
    0,
    reviewTasks.findIndex((t) => t.id === selected.id)
  );

  useEffect(() => {
    setViewMode("edit");
  }, [selected.id]);

  const draft: ReviewDraft = useMemo(
    () => taskDraft ?? buildInitialDraft(selected),
    [taskDraft, selected]
  );

  const lockCountdown = useCallback((taskId: number) => {
    if (pausedSentRef.current.has(taskId)) return;
    pausedSentRef.current.add(taskId);
    api.pauseReviewTimer(taskId).catch(() => {});
  }, []);

  const updateDraft = useCallback(
    (patch: Partial<ReviewDraft>) => {
      lockCountdown(selected.id);
      const current =
        useAppStore.getState().reviewDrafts[selected.id] ?? buildInitialDraft(selected);
      setReviewDraft(selected.id, { ...current, ...patch, dirty: true });
    },
    [selected, lockCountdown, setReviewDraft]
  );

  const handleTogglePrefix = (prefix: string) => {
    const current = draft.title;
    const next = current.startsWith(prefix)
      ? current.slice(prefix.length)
      : sliceByCodePoints(`${prefix}${current}`, 80);
    updateDraft({ title: next });
  };

  const handleRestoreAi = () => {
    clearReviewDraft(selected.id);
    toast.info("已还原为 AI 初版内容");
  };

  const handleCopyOriginalTitle = async () => {
    if (!selected.original_title) return;
    try {
      await navigator.clipboard.writeText(selected.original_title);
      toast.success("已复制原视频标题");
    } catch {
      toast.error("复制失败");
    }
  };

  const handlePrevReview = useCallback(() => {
    if (reviewTasks.length <= 1) return;
    const prev =
      reviewTasks[(selectedIndex - 1 + reviewTasks.length) % reviewTasks.length];
    if (prev) onSelectReviewTask(prev.id);
  }, [reviewTasks, selectedIndex, onSelectReviewTask]);

  const handleNextReview = useCallback(() => {
    if (reviewTasks.length <= 1) return;
    const next = reviewTasks[(selectedIndex + 1) % reviewTasks.length];
    if (next) onSelectReviewTask(next.id);
  }, [reviewTasks, selectedIndex, onSelectReviewTask]);

  const handleApprove = useCallback(async () => {
    if (submitting || regenerating || batchApproving) return;
    const flushedTags = tagInputRef.current?.flushDraft();
    const current =
      useAppStore.getState().reviewDrafts[selected.id] ?? buildInitialDraft(selected);
    const finalTitle = current.title.trim();
    if (!finalTitle) {
      toast.error("投稿标题不能为空，请先填写标题");
      return;
    }
    setSubmitting(true);
    try {
      await api.submitReview(selected.id, {
        action: "approve",
        title: finalTitle,
        description: current.description.trim(),
        tags: flushedTags ?? current.tags,
        tid: Number(current.tid),
      });
      clearReviewDraft(selected.id);
      pausedSentRef.current.delete(selected.id);
      toast.success("审核通过，已送入下载通道");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "提交失败");
    } finally {
      setSubmitting(false);
    }
  }, [selected, submitting, regenerating, batchApproving, clearReviewDraft, loadState]);

  const handleApproveAll = useCallback(async () => {
    if (reviewTasks.length === 0 || submitting || regenerating || batchApproving) return;
    const flushedTags = tagInputRef.current?.flushDraft();
    const drafts = useAppStore.getState().reviewDrafts;
    const items = reviewTasks.map((t) => {
      const current = drafts[t.id] ?? buildInitialDraft(t);
      const title = (current.title.trim() || t.review_title || t.original_title || "").trim();
      return {
        task_id: t.id,
        action: "approve" as const,
        title,
        description: current.description.trim(),
        tags: t.id === selected.id ? (flushedTags ?? current.tags) : current.tags,
        tid: Number(current.tid),
      };
    });
    if (items.some((item) => !item.title)) {
      toast.error("存在标题为空的待审任务，请先补全标题");
      return;
    }
    setBatchApproving(true);
    try {
      const res = await api.batchSubmitReview(items);
      for (const t of res.tasks) {
        clearReviewDraft(t.id);
        pausedSentRef.current.delete(t.id);
      }
      if (res.failed_count > 0) {
        toast.warning(`已批量通过 ${res.processed_count} 条，${res.failed_count} 条跳过`);
      } else {
        toast.success(`已批量通过 ${res.processed_count} 条待审视频`);
      }
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "批量通过失败");
      await loadState().catch(() => {});
    } finally {
      setBatchApproving(false);
    }
  }, [reviewTasks, selected.id, submitting, regenerating, batchApproving, clearReviewDraft, loadState]);

  const handleSkip = useCallback(async () => {
    if (submitting || regenerating || batchApproving) return;
    setSubmitting(true);
    try {
      await api.submitReview(selected.id, { action: "skip" });
      clearReviewDraft(selected.id);
      pausedSentRef.current.delete(selected.id);
      toast.info("已跳过该视频");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "跳过失败");
    } finally {
      setSubmitting(false);
    }
  }, [selected, submitting, regenerating, batchApproving, clearReviewDraft, loadState]);

  const handleRegenerate = useCallback(async () => {
    if (submitting || regenerating || batchApproving) return;
    setRegenerating(true);
    lockCountdown(selected.id);
    try {
      const res = await api.regenerateAi(selected.id);
      const t = res.task;
      setReviewDraft(selected.id, {
        title: t.review_title || "",
        description: t.review_description || "",
        tags: t.review_tags || [],
        tid: t.review_tid || 171,
        dirty: false,
      });
      toast.success("AI 已重新生成方案");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "AI 重新生成失败");
    } finally {
      setRegenerating(false);
    }
  }, [
    selected,
    submitting,
    regenerating,
    batchApproving,
    lockCountdown,
    setReviewDraft,
    loadState,
  ]);

  const handleCancel = useCallback(async () => {
    try {
      await api.cancelTask(selected.id);
      clearReviewDraft(selected.id);
      pausedSentRef.current.delete(selected.id);
      toast.info("已取消该任务");
      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "取消失败");
    }
  }, [selected, clearReviewDraft, loadState]);

  // Global keyboard shortcuts when reviewing on Queue tab
  useEffect(() => {
    if (activeTab !== "queue") return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (document.querySelector('[role="dialog"]') !== null) return;
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        handleApprove();
      } else if (e.altKey && !e.ctrlKey && !e.metaKey) {
        const key = e.key.toLowerCase();
        if (key === "s") {
          e.preventDefault();
          handleSkip();
        } else if (key === "r") {
          e.preventDefault();
          handleRegenerate();
        } else if (key === "p") {
          e.preventDefault();
          setViewMode((m) => (m === "preview" ? "edit" : "preview"));
        } else if (key === "o") {
          e.preventDefault();
          setViewMode((m) => (m === "source" ? "edit" : "source"));
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          handlePrevReview();
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          handleNextReview();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    activeTab,
    handleApprove,
    handleSkip,
    handleRegenerate,
    handlePrevReview,
    handleNextReview,
  ]);

  const categoryDisplay = useMemo(
    () => findCategoryDisplay(meta?.categories ?? [], draft.tid),
    [meta?.categories, draft.tid]
  );

  const aiCategoryDisplay = useMemo(
    () =>
      selected.review_tid
        ? findCategoryDisplay(meta?.categories ?? [], selected.review_tid)
        : null,
    [meta?.categories, selected.review_tid]
  );
  const isTidOverridden =
    Boolean(selected.review_tid) && Number(draft.tid) !== Number(selected.review_tid);
  const aiCategoryLabel = aiCategoryDisplay
    ? `${aiCategoryDisplay.groupLabel} / ${aiCategoryDisplay.leafName} (${selected.review_tid})`
    : selected.review_tid
    ? `分区 #${selected.review_tid}`
    : "";

  const titleLen = draft.title.trim().length;
  const isGoldenTitle = titleLen > 0 && titleLen <= 32;
  const origTags = selected.original_tags || [];

  const handleEnableNotify = async () => {
    if (typeof Notification === "undefined") return;
    try {
      const perm = await Notification.requestPermission();
      setNotifyPerm(perm);
      if (perm === "granted") toast.success("已开启桌面审核提醒");
      else toast.info("浏览器未允许桌面通知");
    } catch {
      toast.error("当前浏览器不支持桌面通知");
    }
  };

  return (
    <Card className="animate-editorial-in flex h-full min-h-0 flex-col overflow-hidden border-primary/25">
      {/* Top Countdown Progress Beam (isolated from editor form) */}
      <ReviewCountdownBeam taskId={selected.id} />

      {/* Compact Studio Header */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/75 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-bold tracking-tight">审稿工作室</span>
          <span className="num-tabular font-mono text-xs text-muted-foreground">
            #{selected.id}
          </span>

          {reviewTasks.length > 1 && (
            <div className="inline-flex items-center rounded-lg border border-border/80 bg-secondary/50 p-0.5">
              <button
                type="button"
                onClick={handlePrevReview}
                title="上一条待审 (Alt+←)"
                className="flex h-5 w-5 items-center justify-center rounded-md text-muted-foreground hover:bg-card hover:text-foreground cursor-pointer"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>
              <span className="num-tabular px-1.5 text-[11px] font-semibold text-foreground">
                {selectedIndex + 1} / {reviewTasks.length}
              </span>
              <button
                type="button"
                onClick={handleNextReview}
                title="下一条待审 (Alt+→)"
                className="flex h-5 w-5 items-center justify-center rounded-md text-muted-foreground hover:bg-card hover:text-foreground cursor-pointer"
              >
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          {draft.dirty && (
            <Badge variant="cyan" className="px-1.5 py-0 text-[10px]">
              草稿未提交
            </Badge>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* View Mode Segmented Switch */}
          <div className="inline-flex items-center rounded-xl bg-secondary/75 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setViewMode("edit")}
              className={cn(
                "inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition-all cursor-pointer",
                viewMode === "edit"
                  ? "bg-card text-foreground shadow-2xs"
                  : "text-muted-foreground hover:text-foreground"
              )}
            >
              <PencilLine className="h-3 w-3" />
              编辑
            </button>
            <button
              type="button"
              onClick={() => setViewMode("preview")}
              title="B 站首页卡片预览 (Alt+P)"
              className={cn(
                "inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition-all cursor-pointer",
                viewMode === "preview"
                  ? "bg-card text-primary shadow-2xs"
                  : "text-muted-foreground hover:text-foreground"
              )}
            >
              <Tv className="h-3 w-3" />
              B站预览
            </button>
            <button
              type="button"
              onClick={() => setViewMode("source")}
              title="原文与改写对照 (Alt+O)"
              className={cn(
                "inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition-all cursor-pointer",
                viewMode === "source"
                  ? "bg-card text-[#0086B8] dark:text-[#6CD3FA] shadow-2xs"
                  : "text-muted-foreground hover:text-foreground"
              )}
            >
              <BookOpen className="h-3 w-3" />
              原文对照
            </button>
          </div>

          <ReviewCountdownControls taskId={selected.id} onLock={lockCountdown} />

          {notifyPerm === "default" && (
            <Button
              size="xs"
              variant="outline"
              onClick={handleEnableNotify}
              title="开启浏览器桌面审稿提醒"
              className="h-7 px-2 text-[11px]"
            >
              <Bell className="h-3 w-3" />
            </Button>
          )}

          {reviewTasks.length > 1 && (
            <ConfirmButton
              size="xs"
              variant="outline"
              confirmLabel={`全部通过 (${reviewTasks.length})?`}
              onConfirm={handleApproveAll}
              disabled={submitting || batchApproving || regenerating}
              className="h-7 px-2 text-[11px]"
            >
              <CheckCheck className="h-3.5 w-3.5 text-primary" />
              全部通过
            </ConfirmButton>
          )}

          <ConfirmButton
            size="xs"
            variant="ghost"
            confirmLabel="确认取消?"
            onConfirm={handleCancel}
            disabled={submitting || batchApproving}
            className="h-7 px-2 text-[11px] text-muted-foreground hover:text-destructive"
          >
            取消
          </ConfirmButton>
        </div>
      </div>

      {/* Slim 1-Line Source Reference Bar (No Duplicate Thumbnail) */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border/60 bg-secondary/35 px-4 py-1.5 text-xs">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span className="shrink-0 rounded bg-red-500/12 px-1.5 py-0.5 text-[10px] font-semibold text-red-600 dark:text-red-400">
            YT 原标题
          </span>
          <span
            className="truncate font-medium text-foreground/90"
            title={selected.original_title || selected.url}
          >
            {selected.original_title || selected.url}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-2 text-[11px] text-muted-foreground">
          {selected.original_title && (
            <button
              type="button"
              onClick={handleCopyOriginalTitle}
              className="inline-flex items-center gap-1 hover:text-foreground cursor-pointer"
            >
              <Copy className="h-3 w-3" />
              <span className="hidden sm:inline">复制</span>
            </button>
          )}
          <a
            href={safeHref(selected.url)}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 font-medium text-cyan hover:underline"
          >
            <span>原视频</span>
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </div>

      {/* Independent Scrollable Workspace Body */}
      <div className="min-h-0 flex-1 overflow-y-auto p-4 sm:p-5">
        {viewMode === "edit" && (
          <div className="grid grid-cols-1 gap-5 2xl:grid-cols-[minmax(0,1fr)_304px]">
            {/* Editorial Form */}
            <div className="min-w-0 space-y-4">
              {/* Title Field + Quick Prefixes */}
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-foreground/90">投稿标题</span>
                    <div className="flex items-center gap-1">
                      {TITLE_PREFIXES.map((prefix) => {
                        const active = draft.title.startsWith(prefix);
                        return (
                          <button
                            key={prefix}
                            type="button"
                            disabled={submitting}
                            onClick={() => handleTogglePrefix(prefix)}
                            className={cn(
                              "rounded-md px-1.5 py-0.5 text-[11px] font-medium transition-colors cursor-pointer",
                              active
                                ? "bg-primary/15 text-primary"
                                : "bg-secondary text-muted-foreground hover:text-foreground"
                            )}
                          >
                            {prefix}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 text-[11px]">
                    <span
                      className={cn(
                        "hidden sm:inline font-medium",
                        titleLen === 0
                          ? "text-amber-600 dark:text-amber-400"
                          : isGoldenTitle
                          ? "text-emerald-600 dark:text-emerald-400"
                          : "text-muted-foreground"
                      )}
                    >
                      {titleLen === 0
                        ? "缺少标题"
                        : isGoldenTitle
                        ? "首屏完整"
                        : "超双行可能截断"}
                    </span>
                    <span
                      className={cn(
                        "num-tabular font-medium",
                        draft.title.length >= 76
                          ? "text-amber-600 dark:text-amber-400"
                          : "text-muted-foreground"
                      )}
                    >
                      {draft.title.length} / 80
                    </span>
                  </div>
                </div>
                <Input
                  maxLength={80}
                  value={draft.title}
                  disabled={submitting || batchApproving}
                  onFocus={() => lockCountdown(selected.id)}
                  onChange={(e) => updateDraft({ title: e.target.value })}
                  className="h-10 text-[15px] font-medium"
                />
              </div>

              {/* Description Field */}
              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-foreground/90">视频简介</span>
                  <span className="num-tabular text-[11px] text-muted-foreground">
                    {draft.description.length} / 2000
                  </span>
                </div>
                <Textarea
                  rows={4}
                  maxLength={2000}
                  value={draft.description}
                  disabled={submitting || batchApproving}
                  onFocus={() => lockCountdown(selected.id)}
                  onChange={(e) => updateDraft({ description: e.target.value })}
                  className="text-sm leading-relaxed"
                />
              </div>

              {/* Tags & Category Grid */}
              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-foreground/90">B 站标签</span>
                    <span
                      className={cn(
                        "num-tabular text-[11px]",
                        draft.tags.length === 0
                          ? "text-amber-600 dark:text-amber-400"
                          : "text-muted-foreground"
                      )}
                    >
                      {draft.tags.length} / 10
                    </span>
                  </div>
                  <TagChipInput
                    ref={tagInputRef}
                    tags={draft.tags}
                    suggestions={selected.original_tags}
                    disabled={submitting || batchApproving}
                    onInteract={() => lockCountdown(selected.id)}
                    onChange={(tags) => updateDraft({ tags })}
                  />
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-foreground/90">B 站分区</span>
                    {isTidOverridden ? (
                      <span className="text-[11px] font-medium text-amber-600 dark:text-amber-400">
                        已手动调整
                      </span>
                    ) : (
                      <span className="text-[11px] text-muted-foreground">
                        支持关键词 / TID 搜索
                      </span>
                    )}
                  </div>
                  <CategoryCombobox
                    categories={meta?.categories ?? []}
                    value={draft.tid}
                    aiRecommendedTid={selected.review_tid}
                    disabled={submitting || batchApproving}
                    onInteract={() => lockCountdown(selected.id)}
                    onChange={(tid) => updateDraft({ tid })}
                  />
                  {(selected.tid_reason || isTidOverridden) && (
                    <div
                      className={cn(
                        "rounded-xl border px-3 py-2 text-xs transition-colors",
                        isTidOverridden
                          ? "border-border/80 bg-secondary/45"
                          : "border-cyan/25 bg-cyan/[0.06] dark:border-cyan/30 dark:bg-cyan/[0.09]"
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <Sparkles
                            className={cn(
                              "h-3.5 w-3.5 shrink-0",
                              isTidOverridden
                                ? "text-muted-foreground"
                                : "text-[#0086B8] dark:text-[#6CD3FA]"
                            )}
                          />
                          <span
                            className={cn(
                              "shrink-0 text-[11px] font-semibold",
                              isTidOverridden
                                ? "text-foreground/80"
                                : "text-[#007CA8] dark:text-[#7CD8FB]"
                            )}
                          >
                            {isTidOverridden ? "AI 原推荐" : "AI 推荐"}
                          </span>
                          {aiCategoryLabel && (
                            <span
                              className={cn(
                                "num-tabular truncate rounded-md px-1.5 py-0.5 text-[11px] font-medium",
                                isTidOverridden
                                  ? "bg-card/90 text-muted-foreground ring-1 ring-border/70"
                                  : "bg-cyan/12 text-[#007CA8] dark:bg-cyan/18 dark:text-[#8BE0FC]"
                              )}
                            >
                              {aiCategoryLabel}
                            </span>
                          )}
                        </div>

                        {isTidOverridden ? (
                          <button
                            type="button"
                            disabled={submitting || batchApproving}
                            onClick={() => updateDraft({ tid: selected.review_tid })}
                            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-border/80 bg-card px-2 py-0.5 text-[11px] font-medium text-foreground/90 transition-colors hover:border-cyan/50 hover:text-[#0086B8] disabled:cursor-not-allowed disabled:opacity-50 dark:hover:text-[#6CD3FA] cursor-pointer"
                          >
                            <RotateCcw className="h-3 w-3" />
                            恢复推荐
                          </button>
                        ) : (
                          <span className="shrink-0 text-[10px] font-medium text-[#0086B8]/75 dark:text-[#7CD8FB]/75">
                            已采纳
                          </span>
                        )}
                      </div>

                      {selected.tid_reason && (
                        <p
                          className={cn(
                            "mt-1.5 text-[11.5px] leading-relaxed",
                            isTidOverridden
                              ? "text-muted-foreground"
                              : "text-[#0A5A78] dark:text-[#BCEBFE]"
                          )}
                        >
                          {selected.tid_reason}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              </div>
            </div>

            {/* Side-by-side Live BiliCardPreview on ultra-wide 2xl+ viewports */}
            <div className="hidden 2xl:block">
              <div className="sticky top-0">
                <BiliCardPreview
                  thumbnailUrl={selected.thumbnail_url}
                  title={draft.title}
                  description={draft.description}
                  tags={draft.tags}
                  categoryLabel={
                    categoryDisplay
                      ? `${categoryDisplay.groupLabel} · ${categoryDisplay.leafName}`
                      : ""
                  }
                />
              </div>
            </div>
          </div>
        )}

        {viewMode === "preview" && (
          <div className="mx-auto max-w-md space-y-3 py-1">
            <BiliCardPreview
              thumbnailUrl={selected.thumbnail_url}
              title={draft.title}
              description={draft.description}
              tags={draft.tags}
              categoryLabel={
                categoryDisplay
                  ? `${categoryDisplay.groupLabel} · ${categoryDisplay.leafName}`
                  : ""
              }
            />
            <div className="flex justify-center">
              <Button size="xs" variant="outline" onClick={() => setViewMode("edit")}>
                <PencilLine className="h-3.5 w-3.5" />
                返回编辑表单
              </Button>
            </div>
          </div>
        )}

        {viewMode === "source" && (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            {/* Left: Original YouTube Metadata */}
            <div className="space-y-3 rounded-2xl border border-border/80 bg-secondary/30 p-4">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-foreground">YouTube 原始信息</span>
                <a
                  href={safeHref(selected.url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-xs text-cyan hover:underline"
                >
                  打开原视频
                  <ExternalLink className="h-3 w-3" />
                </a>
              </div>

              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">原始标题</div>
                <div className="rounded-xl border border-border/70 bg-card p-2.5 text-sm font-medium text-foreground">
                  {selected.original_title || "（无原标题）"}
                </div>
              </div>

              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">原始简介</div>
                <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border/70 bg-card p-2.5 font-sans text-xs leading-relaxed text-foreground/90">
                  {selected.original_description || "（无原始简介）"}
                </pre>
              </div>

              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">
                  原始标签 ({origTags.length})
                </div>
                {origTags.length > 0 ? (
                  <div className="flex flex-wrap gap-1.5">
                    {origTags.map((tag, i) => (
                      <span
                        key={`${tag}-${i}`}
                        className="rounded-lg border border-border/70 bg-card px-2 py-0.5 text-[11px] text-muted-foreground"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground">（无原始标签）</p>
                )}
              </div>
            </div>

            {/* Right: Current Draft Snapshot */}
            <div className="space-y-3 rounded-2xl border border-primary/25 bg-primary/[0.03] p-4">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-primary">当前待投稿稿件</span>
                <Button size="xs" variant="ghost" onClick={() => setViewMode("edit")}>
                  <PencilLine className="h-3 w-3" />
                  继续编辑
                </Button>
              </div>

              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">投稿标题</div>
                <div className="rounded-xl border border-border/70 bg-card p-2.5 text-sm font-medium text-foreground">
                  {draft.title || "（未填写）"}
                </div>
              </div>

              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">视频简介</div>
                <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border/70 bg-card p-2.5 font-sans text-xs leading-relaxed text-foreground/90">
                  {draft.description || "（未填写）"}
                </pre>
              </div>

              <div className="space-y-1">
                <div className="text-[11px] font-semibold text-muted-foreground">
                  B 站标签 ({draft.tags.length}) · 分区{" "}
                  {categoryDisplay ? `${categoryDisplay.groupLabel} / ${categoryDisplay.leafName}` : `#${draft.tid}`}
                </div>
                {draft.tags.length > 0 ? (
                  <div className="flex flex-wrap gap-1.5">
                    {draft.tags.map((tag, i) => (
                      <span
                        key={`${tag}-${i}`}
                        className="rounded-lg bg-primary/12 px-2 py-0.5 text-[11px] font-medium text-primary"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-amber-600 dark:text-amber-400">尚未添加标签</p>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Sticky Bottom Footer Action Bar — Always Visible */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-t border-border/75 bg-card px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
          <div className="hidden items-center gap-1.5 xl:flex">
            <Keyboard className="h-3.5 w-3.5" />
            <span>
              <kbd className="rounded border border-border bg-secondary px-1 py-0.5 font-mono text-[10px]">
                Ctrl+Enter
              </kbd>{" "}
              通过 ·{" "}
              <kbd className="rounded border border-border bg-secondary px-1 py-0.5 font-mono text-[10px]">
                Alt+S
              </kbd>{" "}
              跳过 ·{" "}
              <kbd className="rounded border border-border bg-secondary px-1 py-0.5 font-mono text-[10px]">
                Alt+R
              </kbd>{" "}
              重生 ·{" "}
              <kbd className="rounded border border-border bg-secondary px-1 py-0.5 font-mono text-[10px]">
                Alt+P/O
              </kbd>{" "}
              预览/对照
            </span>
          </div>

          {draft.dirty && (
            <Button
              size="xs"
              variant="ghost"
              disabled={submitting || regenerating}
              onClick={handleRestoreAi}
            >
              <RotateCcw className="h-3 w-3" />
              还原 AI 初版
            </Button>
          )}
        </div>

        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={submitting || regenerating || batchApproving}
            onClick={handleSkip}
          >
            <SkipForward className="h-3.5 w-3.5" />
            跳过
          </Button>
          <Button
            size="sm"
            variant="softCyan"
            disabled={submitting || regenerating || batchApproving}
            onClick={handleRegenerate}
          >
            <Sparkles className={cn("h-3.5 w-3.5", regenerating && "animate-spin")} />
            {regenerating ? "AI 重写中..." : "重新 AI 生成"}
          </Button>
          <Button
            size="sm"
            disabled={submitting || regenerating || batchApproving}
            onClick={handleApprove}
          >
            <Check className="h-3.5 w-3.5" />
            确认并加入下载
          </Button>
        </div>
      </div>
    </Card>
  );
}
