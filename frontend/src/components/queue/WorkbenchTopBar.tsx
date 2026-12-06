import { memo, useEffect, useMemo, useRef, useState } from "react";
import {
  Clock,
  CloudUpload,
  Download,
  FastForward,
  Link2,
  ListPlus,
  Loader2,
  Pause,
  Play,
  Plus,
  Sparkles,
  UserCheck,
  Video,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";

export type QueueFilter = "all" | "review" | "pipeline" | "waiting";

interface WorkbenchTopBarProps {
  activeFilter: QueueFilter;
  onSelectFilter: (filter: QueueFilter) => void;
  onJumpToReview: () => void;
}

const QUICK_LIMITS = [
  { label: "不限", value: "0" },
  { label: "5 条", value: "5" },
  { label: "10 条", value: "10" },
  { label: "20 条", value: "20" },
];

type DetectedKind = "empty" | "single" | "playlist" | "channel" | "multi";

function classifyInputLines(lines: string[]): DetectedKind {
  if (lines.length === 0) return "empty";
  if (lines.length > 1) return "multi";
  const u = lines[0].toLowerCase();
  if (u.includes("list=") || u.includes("/playlist")) return "playlist";
  if (
    u.includes("/@") ||
    u.includes("/channel/") ||
    u.includes("/c/") ||
    u.includes("/user/") ||
    u.endsWith("/videos")
  ) {
    return "channel";
  }
  return "single";
}

function looksLikeYouTubeUrl(text: string): boolean {
  return /(?:youtube\.com|youtu\.be)\//i.test(text);
}

function formatDuration(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m > 0 ? `${m}m${String(s).padStart(2, "0")}s` : `${s}s`;
}

const PipelineStatusBar = memo(function PipelineStatusBar({
  activeFilter,
  onSelectFilter,
  onJumpToReview,
}: WorkbenchTopBarProps) {
  const worker = useAppStore((s) => s.worker);
  const queue = useAppStore((s) => s.queue);
  const sseDisconnected = useAppStore((s) => s.sseDisconnected);
  const pauseToggling = useAppStore((s) => s.pauseToggling);
  const toggleQueuePause = useAppStore((s) => s.toggleQueuePause);
  const setWorker = useAppStore((s) => s.setWorker);
  const [skippingCooldown, setSkippingCooldown] = useState(false);

  const { preprocessCount, reviewCount, activeDownload, bufferedCount, activeUpload } = useMemo(() => {
    let pre = 0;
    let rev = 0;
    let buf = 0;
    let dl: (typeof queue)[number] | undefined;
    let up: (typeof queue)[number] | undefined;
    for (const t of queue) {
      if (t.status === "extracting" || t.status === "rewriting") pre += 1;
      else if (t.status === "awaiting_review") rev += 1;
      else if (t.status === "downloading" && !dl) dl = t;
      else if (t.status === "ready_to_upload") buf += 1;
      else if (t.status === "uploading" && !up) up = t;
    }
    return {
      preprocessCount: pre,
      reviewCount: rev,
      activeDownload: dl,
      bufferedCount: buf,
      activeUpload: up,
    };
  }, [queue]);

  const dlProgress = activeDownload
    ? worker.progress_by_task?.[String(activeDownload.id)]?.percent ??
      (worker.progress?.task_id === activeDownload.id ? worker.progress.percent : 0) ??
      0
    : 0;
  const upProgress = activeUpload
    ? worker.progress_by_task?.[String(activeUpload.id)]?.percent ??
      (worker.progress?.task_id === activeUpload.id ? worker.progress.percent : 0) ??
      0
    : 0;

  const inCooldown = !worker.paused && worker.cooldown_remaining > 0 && !activeUpload;

  let statusLabel = "就绪";
  let statusVariant: "ok" | "warn" | "danger" | "cyan" = "ok";
  if (sseDisconnected) {
    statusLabel = "断开";
    statusVariant = "danger";
  } else if (worker.paused) {
    statusLabel = "已暂停";
    statusVariant = "danger";
  } else if (worker.cooldown_remaining > 0) {
    statusLabel = `冷却 ${formatDuration(worker.cooldown_remaining)}`;
    statusVariant = "warn";
  } else if (worker.current_task_id || preprocessCount > 0 || activeDownload || activeUpload) {
    statusLabel = "运行中";
    statusVariant = "cyan";
  }

  const handleTogglePause = async () => {
    try {
      const next = await toggleQueuePause();
      if (next) {
        toast.success(next.paused ? "已暂停队列" : "已恢复队列");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "操作失败");
    }
  };

  const handleSkipCooldown = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (skippingCooldown) return;
    setSkippingCooldown(true);
    try {
      const next = await api.skipCooldown();
      setWorker(next);
      toast.success("已跳过防风控冷却");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "操作失败");
    } finally {
      setSkippingCooldown(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 xl:justify-end">
      <div className="flex flex-wrap items-center gap-1.5">
        {/* Stage 1: AI Preprocess */}
        <button
          type="button"
          onClick={() => onSelectFilter(activeFilter === "pipeline" ? "all" : "pipeline")}
          title="筛选活跃执行中的任务"
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-xl border px-2.5 text-xs transition-colors cursor-pointer",
            preprocessCount > 0
              ? "border-cyan/40 bg-cyan/[0.08] text-[#0086B8] dark:text-[#6CD3FA]"
              : "border-border/75 bg-background/60 text-muted-foreground hover:bg-secondary/70 hover:text-foreground"
          )}
        >
          <Sparkles className={cn("h-3.5 w-3.5", preprocessCount > 0 && "animate-pulse")} />
          <span className="hidden sm:inline">AI</span>
          <span className="num-tabular font-semibold">
            {preprocessCount > 0 ? preprocessCount : "0"}
          </span>
        </button>

        {/* Stage 2: Human Review */}
        <button
          type="button"
          onClick={() => {
            if (reviewCount > 0) {
              onJumpToReview();
            } else {
              onSelectFilter(activeFilter === "review" ? "all" : "review");
            }
          }}
          title="快速定位到人工审稿任务"
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-xl border px-2.5 text-xs transition-colors cursor-pointer",
            reviewCount > 0
              ? "border-primary/45 bg-primary/[0.09] text-primary shadow-2xs"
              : "border-border/75 bg-background/60 text-muted-foreground hover:bg-secondary/70 hover:text-foreground"
          )}
        >
          <UserCheck className="h-3.5 w-3.5" />
          <span>待审</span>
          <span className="num-tabular font-semibold">
            {reviewCount}
            {reviewCount > 0 &&
              worker.review.remaining !== null &&
              worker.review.remaining !== undefined &&
              !worker.review.countdown_paused &&
              !worker.paused &&
              ` · ${worker.review.remaining}s`}
          </span>
        </button>

        {/* Stage 3: Download / Buffer */}
        <button
          type="button"
          onClick={() => onSelectFilter(activeFilter === "pipeline" ? "all" : "pipeline")}
          title="查看下载与缓冲任务"
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-xl border px-2.5 text-xs transition-colors cursor-pointer",
            activeDownload
              ? "border-cyan/40 bg-cyan/[0.08] text-[#0086B8] dark:text-[#6CD3FA]"
              : bufferedCount > 0
              ? "border-emerald-500/35 bg-emerald-500/[0.08] text-emerald-700 dark:text-emerald-400"
              : "border-border/75 bg-background/60 text-muted-foreground hover:bg-secondary/70 hover:text-foreground"
          )}
        >
          <Download className="h-3.5 w-3.5" />
          <span className="num-tabular font-semibold">
            {activeDownload
              ? `${dlProgress}%`
              : bufferedCount > 0
              ? `缓冲 ${bufferedCount}`
              : "下载"}
          </span>
        </button>

        {/* Stage 4: Upload / Cooldown */}
        <div
          onClick={() => onSelectFilter(activeFilter === "pipeline" ? "all" : "pipeline")}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectFilter(activeFilter === "pipeline" ? "all" : "pipeline");
            }
          }}
          title={inCooldown ? "防风控投稿冷却中" : "查看 B 站投稿任务"}
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-xl border px-2.5 text-xs transition-colors cursor-pointer",
            activeUpload
              ? "border-cyan/40 bg-cyan/[0.08] text-[#0086B8] dark:text-[#6CD3FA]"
              : inCooldown
              ? "border-amber-500/40 bg-amber-500/[0.09] text-amber-700 dark:text-amber-300"
              : "border-border/75 bg-background/60 text-muted-foreground hover:bg-secondary/70 hover:text-foreground"
          )}
        >
          {inCooldown ? <Clock className="h-3.5 w-3.5" /> : <CloudUpload className="h-3.5 w-3.5" />}
          <span className="num-tabular font-semibold">
            {activeUpload
              ? `投稿 ${upProgress}%`
              : inCooldown
              ? `冷却 ${formatDuration(worker.cooldown_remaining)}`
              : "投稿"}
          </span>
          {inCooldown && (
            <button
              type="button"
              disabled={skippingCooldown}
              onClick={handleSkipCooldown}
              title="立即跳过防风控冷却"
              className="ml-0.5 inline-flex items-center gap-0.5 rounded-md bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 transition-colors hover:bg-amber-500/30 disabled:opacity-50 dark:text-amber-200 cursor-pointer"
            >
              <FastForward className="h-2.5 w-2.5" />
              跳过
            </button>
          )}
        </div>
      </div>

      <div className="hidden h-5 w-px bg-border/80 xl:block" />

      {/* Worker Global Status & Pause Toggle */}
      <div className="flex items-center gap-1.5">
        <Badge
          variant={statusVariant}
          dot
          pulse={statusVariant === "cyan" || statusVariant === "warn"}
          className="num-tabular h-7 px-2 text-[11px]"
        >
          {statusLabel}
        </Badge>

        <Button
          size="xs"
          variant={worker.paused ? "default" : "outline"}
          disabled={pauseToggling}
          onClick={handleTogglePause}
          className="h-8 px-2.5 text-xs"
        >
          {pauseToggling ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : worker.paused ? (
            <Play className="h-3.5 w-3.5" />
          ) : (
            <Pause className="h-3.5 w-3.5" />
          )}
          <span>
            {pauseToggling
              ? worker.paused
                ? "恢复中"
                : "暂停中"
              : worker.paused
              ? "恢复"
              : "暂停"}
          </span>
        </Button>
      </div>
    </div>
  );
});

export function WorkbenchTopBar({
  activeFilter,
  onSelectFilter,
  onJumpToReview,
}: WorkbenchTopBarProps) {
  const activeTab = useAppStore((s) => s.activeTab);
  const defaultLimit = useAppStore((s) => s.settings?.default_batch_limit ?? 0);
  const loadState = useAppStore((s) => s.loadState);

  const [rawInput, setRawInput] = useState("");
  const [limit, setLimit] = useState(String(defaultLimit));
  const [submitting, setSubmitting] = useState(false);
  const [batchTrayOpen, setBatchTrayOpen] = useState(false);

  const formRef = useRef<HTMLFormElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    setLimit(String(defaultLimit));
  }, [defaultLimit]);

  const lines = useMemo(
    () =>
      rawInput
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean),
    [rawInput]
  );

  const isMultiLine = rawInput.includes("\n") || lines.length > 1;
  const kind = classifyInputLines(lines);
  const showBatchLimit =
    kind === "playlist" ||
    kind === "channel" ||
    (kind === "multi" &&
      lines.some((l) => {
        const k = classifyInputLines([l]);
        return k === "playlist" || k === "channel";
      }));

  // Auto-open floating batch tray when playlist / channel / multiline is detected
  const trayVisible = batchTrayOpen || isMultiLine || showBatchLimit;

  useEffect(() => {
    if (!trayVisible) return;
    const onMouseDown = (e: MouseEvent) => {
      if (formRef.current && !formRef.current.contains(e.target as Node)) {
        if (!isMultiLine && !showBatchLimit) {
          setBatchTrayOpen(false);
        }
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setBatchTrayOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [trayVisible, isMultiLine, showBatchLimit]);

  // Global Ctrl+V quick enqueue when not typing in any form field
  useEffect(() => {
    if (activeTab !== "queue") return;
    const onWindowPaste = (e: ClipboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      const text = e.clipboardData?.getData("text")?.trim() ?? "";
      if (!text || !looksLikeYouTubeUrl(text)) return;
      e.preventDefault();
      setRawInput((prev) => (prev.trim() ? `${prev.trim()}\n${text}` : text));
      if (text.includes("\n")) {
        setBatchTrayOpen(true);
        window.setTimeout(() => textareaRef.current?.focus(), 20);
      } else {
        window.setTimeout(() => inputRef.current?.focus(), 20);
      }
      toast.info("已识别剪贴板 YouTube 链接，按 Enter 即可加入队列");
    };
    window.addEventListener("paste", onWindowPaste);
    return () => window.removeEventListener("paste", onWindowPaste);
  }, [activeTab]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!lines.length || submitting) return;

    const parsedLimit = limit.trim() === "" ? 0 : Math.max(0, Number(limit) || 0);
    setSubmitting(true);
    try {
      if (lines.length === 1) {
        try {
          const res = await api.enqueueTask(lines[0], parsedLimit);
          setRawInput("");
          setBatchTrayOpen(false);
          toast.success(`已加入 ${res.added_count} 条，跳过重复 ${res.skipped_count} 条`);
        } catch (err) {
          toast.error(err instanceof Error ? err.message : "加入队列失败");
        }
      } else {
        const res = await api.batchEnqueueTasks(lines, parsedLimit);
        const failedLines = res.failed.map((f) => f.url);
        if (failedLines.length === 0) {
          setRawInput("");
          setBatchTrayOpen(false);
          toast.success(`已加入 ${res.added_count} 条，跳过重复 ${res.skipped_count} 条`);
        } else {
          setRawInput(failedLines.join("\n"));
          toast.warning(
            `批量入队完成：新增 ${res.added_count} 条，跳过 ${res.skipped_count} 条，${failedLines.length} 条解析失败（已保留）`
          );
        }
      }

      await loadState();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "批量入队失败");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <header className="editorial-card relative z-20 shrink-0 rounded-2xl border border-border/90 bg-card px-3 py-2.5">
      <div className="flex flex-col gap-2.5 xl:flex-row xl:items-center xl:justify-between">
        {/* Left: Compact Enqueue Form with Floating Batch Popover */}
        <form
          ref={formRef}
          onSubmit={handleSubmit}
          className="relative flex min-w-0 flex-1 items-center gap-1.5"
        >
          <div className="relative min-w-0 flex-1">
            <Link2 className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground/75" />
            <Input
              ref={inputRef}
              value={isMultiLine ? `已输入 ${lines.length} 条链接（点击下方展开区编辑）` : rawInput}
              readOnly={isMultiLine}
              onClick={() => {
                if (isMultiLine) setBatchTrayOpen(true);
              }}
              onChange={(e) => {
                if (!isMultiLine) setRawInput(e.target.value);
              }}
              onPaste={(e) => {
                const text = e.clipboardData.getData("text");
                if (text.includes("\n")) {
                  e.preventDefault();
                  setRawInput((prev) => (prev ? `${prev}\n${text}` : text));
                  setBatchTrayOpen(true);
                  window.setTimeout(() => textareaRef.current?.focus(), 20);
                }
              }}
              placeholder="粘贴 YouTube 视频 / 播放列表 / 频道链接（空白处 Ctrl+V）..."
              autoComplete="off"
              disabled={submitting}
              className="h-9 pl-8.5 pr-20 text-xs sm:text-sm"
            />

            {!isMultiLine && lines.length === 1 && (
              <div className="absolute right-1.5 top-1/2 flex -translate-y-1/2 items-center gap-1">
                {kind === "single" && (
                  <Badge variant="pink" className="px-1.5 py-0 text-[10px]">
                    <Video className="h-2.5 w-2.5" />
                    单视频
                  </Badge>
                )}
                {kind === "playlist" && (
                  <Badge variant="cyan" className="px-1.5 py-0 text-[10px]">
                    列表
                  </Badge>
                )}
                {kind === "channel" && (
                  <Badge variant="cyan" className="px-1.5 py-0 text-[10px]">
                    频道
                  </Badge>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setRawInput("");
                    setBatchTrayOpen(false);
                  }}
                  className="rounded p-0.5 text-muted-foreground hover:bg-secondary hover:text-foreground cursor-pointer"
                  aria-label="清空链接"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            )}
          </div>

          <Button
            type="button"
            size="sm"
            variant={trayVisible ? "softCyan" : "outline"}
            onClick={() => {
              setBatchTrayOpen((v) => !v);
              window.setTimeout(() => textareaRef.current?.focus(), 20);
            }}
            title="展开批量链接输入与条数上限"
            className="h-9 shrink-0 px-2.5 text-xs"
          >
            <ListPlus className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">批量</span>
          </Button>

          <Button
            type="submit"
            size="sm"
            disabled={submitting || lines.length === 0}
            className="h-9 shrink-0 px-3.5 text-xs"
          >
            {submitting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Plus className="h-3.5 w-3.5" />
            )}
            <span>
              {submitting
                ? "解析中..."
                : isMultiLine
                ? `加入 (${lines.length})`
                : "加入队列"}
            </span>
          </Button>

          {/* Floating Popover Tray for Multi-line / Playlist / Channel Batch Controls */}
          {trayVisible && (
            <div className="animate-editorial-in absolute left-0 right-0 top-[calc(100%+8px)] z-30 rounded-2xl border border-border bg-popover p-3.5 shadow-2xl">
              <div className="mb-2 flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                  <Sparkles className="h-3.5 w-3.5 text-primary" />
                  <span>
                    {isMultiLine
                      ? `批量入队模式 · 已识别 ${lines.length} 条链接（自动去重）`
                      : showBatchLimit
                      ? `检测到${kind === "playlist" ? "播放列表" : "频道"}链接，可限定最大导入条数`
                      : "多行批量粘贴模式（每行一个 YouTube 链接）"}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setBatchTrayOpen(false);
                    if (isMultiLine && lines.length === 0) setRawInput("");
                  }}
                  className="rounded-md p-1 text-muted-foreground hover:bg-secondary hover:text-foreground cursor-pointer"
                  aria-label="收起批量面板"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>

              {(batchTrayOpen || isMultiLine) && (
                <Textarea
                  ref={textareaRef}
                  rows={Math.min(7, Math.max(4, lines.length + 1))}
                  value={rawInput}
                  onChange={(e) => setRawInput(e.target.value)}
                  placeholder={"每行粘贴一个 YouTube 单视频 / 播放列表 / 频道链接...\nhttps://www.youtube.com/watch?v=..."}
                  disabled={submitting}
                  className="mb-2.5 font-mono text-xs"
                />
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-secondary/55 px-3 py-2 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-muted-foreground">单次导入上限：</span>
                  {QUICK_LIMITS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setLimit(opt.value)}
                      className={cn(
                        "rounded-lg px-2 py-0.5 text-[11px] font-medium transition-colors cursor-pointer",
                        limit === opt.value
                          ? "bg-cyan text-white shadow-2xs"
                          : "bg-card text-muted-foreground hover:text-foreground"
                      )}
                    >
                      {opt.label}
                    </button>
                  ))}
                  <Input
                    type="number"
                    min={0}
                    value={limit}
                    onChange={(e) => setLimit(e.target.value)}
                    disabled={submitting}
                    aria-label="自定义批量导入上限"
                    className="num-tabular h-6 w-16 rounded-lg px-2 text-center text-xs"
                  />
                </div>

                <div className="flex items-center gap-2">
                  {rawInput && (
                    <button
                      type="button"
                      onClick={() => {
                        setRawInput("");
                        setBatchTrayOpen(false);
                      }}
                      className="text-xs text-muted-foreground hover:text-primary cursor-pointer"
                    >
                      清空
                    </button>
                  )}
                  <Button
                    type="submit"
                    size="xs"
                    disabled={submitting || lines.length === 0}
                  >
                    {submitting ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <ListPlus className="h-3.5 w-3.5" />
                    )}
                    <span>{lines.length > 1 ? `批量加入 (${lines.length})` : "确认加入"}</span>
                  </Button>
                </div>
              </div>
            </div>
          )}
        </form>

        {/* Right: Interactive 4-Stage Pipeline Pills + Worker Controls (isolated from form) */}
        <PipelineStatusBar
          activeFilter={activeFilter}
          onSelectFilter={onSelectFilter}
          onJumpToReview={onJumpToReview}
        />
      </div>
    </header>
  );
}
