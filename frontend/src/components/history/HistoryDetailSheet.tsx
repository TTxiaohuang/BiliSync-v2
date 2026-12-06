import {
  Check,
  Copy,
  ExternalLink,
  Hash,
  RotateCcw,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { findCategoryDisplay } from "@/components/queue/CategoryCombobox";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmButton } from "@/components/ui/confirm-button";
import { Dialog, DialogDescription, DialogTitle, SheetContent } from "@/components/ui/dialog";
import { VideoThumb } from "@/components/ui/VideoThumb";
import { STATUS_META } from "@/lib/constants";
import { safeHref } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { TaskItem } from "@/types/api";

interface HistoryDetailSheetProps {
  task: TaskItem | null;
  onClose: () => void;
  onRetry: (task: TaskItem, reReview: boolean) => Promise<void>;
  onRequestDelete: (task: TaskItem) => void;
}

export function HistoryDetailSheet({
  task,
  onClose,
  onRetry,
  onRequestDelete,
}: HistoryDetailSheetProps) {
  const meta = useAppStore((s) => s.meta);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const handleCopy = async (key: string, text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      toast.success(`已复制${label}`);
      window.setTimeout(() => setCopiedKey(null), 1600);
    } catch {
      toast.error("复制失败");
    }
  };

  if (!task) return null;

  const statusMeta = STATUS_META[task.status] ?? { label: task.status, variant: "muted" as const };
  const category = findCategoryDisplay(meta?.categories ?? [], task.review_tid);
  const canRetry = task.status === "failed" || task.status === "skipped";
  const biliUrl = task.bvid
    ? `https://www.bilibili.com/video/${encodeURIComponent(task.bvid)}`
    : "";

  return (
    <Dialog open={Boolean(task)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent>
        <div className="border-b border-border/80 px-6 py-4 pr-12">
          <div className="flex items-center gap-2">
            <Badge variant={statusMeta.variant} dot>
              {statusMeta.label}
            </Badge>
            <span className="num-tabular font-mono text-xs text-muted-foreground">
              #{task.id} · {task.video_id}
            </span>
          </div>
          <DialogTitle className="mt-2 line-clamp-2 text-base leading-snug">
            {task.review_title || task.original_title || task.url}
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs">
            完成于 {(task.finished_at || task.updated_at || "").replace("T", " ") || "未知时间"}
          </DialogDescription>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
          {/* Large 16:9 Cover */}
          <VideoThumb url={task.thumbnail_url} alt={task.review_title || task.original_title} size="full" className="w-full">
            {category && (
              <span className="absolute bottom-2 left-2 rounded-lg bg-black/75 px-2 py-0.5 text-[11px] font-medium text-white">
                {category.groupLabel} · {category.leafName}
              </span>
            )}
          </VideoThumb>

          {/* Links & BV Copy Bar */}
          <div className="flex flex-wrap items-center gap-2">
            {task.bvid && (
              <>
                <Button size="sm" variant="default" onClick={() => window.open(biliUrl, "_blank", "noopener,noreferrer")}>
                  <ExternalLink className="h-3.5 w-3.5" />
                  前往 B 站 ({task.bvid})
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => handleCopy("bvid", task.bvid, "BV 号")}
                >
                  {copiedKey === "bvid" ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
                  复制 BV
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => handleCopy("biliurl", biliUrl, "B 站链接")}
                >
                  {copiedKey === "biliurl" ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
                  复制链接
                </Button>
              </>
            )}
            <a
              href={safeHref(task.url)}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-8 items-center gap-1.5 rounded-xl border border-border bg-card px-3 text-xs font-medium text-foreground transition-colors hover:border-cyan/50 hover:text-cyan"
            >
              YouTube 原视频
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>

          {/* Error Traceback */}
          {task.error && (
            <div className="rounded-2xl border border-red-400/35 bg-red-500/8 p-3.5 text-xs text-red-700 dark:text-red-300">
              <div className="mb-1 font-semibold">失败原因</div>
              <p className="break-words leading-relaxed">{task.error}</p>
            </div>
          )}

          {/* Original Title Comparison */}
          {task.original_title && task.original_title !== task.review_title && (
            <div className="space-y-1">
              <div className="text-xs font-semibold text-muted-foreground">YouTube 原标题</div>
              <div className="rounded-xl bg-secondary/55 px-3.5 py-2.5 text-xs leading-relaxed text-foreground/90">
                {task.original_title}
              </div>
            </div>
          )}

          {/* Tags */}
          {task.review_tags && task.review_tags.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-xs font-semibold text-muted-foreground">投稿标签</div>
              <div className="flex flex-wrap gap-1.5">
                {task.review_tags.map((tag, idx) => (
                  <span
                    key={`${tag}-${idx}`}
                    className="inline-flex items-center gap-0.5 rounded-lg bg-primary/10 px-2.5 py-1 text-xs font-medium text-primary"
                  >
                    <Hash className="h-3 w-3 opacity-70" />
                    {tag}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Description */}
          {(task.review_description || task.original_description) && (
            <div className="space-y-1.5">
              <div className="text-xs font-semibold text-muted-foreground">投稿简介</div>
              <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap break-words rounded-xl border border-border/75 bg-background/70 p-3.5 font-sans text-xs leading-relaxed text-foreground/90">
                {task.review_description || task.original_description}
              </pre>
            </div>
          )}
        </div>

        {/* Sticky Footer Actions */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/80 bg-card px-6 py-3.5">
          {task.status === "done" ? (
            <Button
              size="sm"
              variant="destructive"
              onClick={() => onRequestDelete(task)}
            >
              <Trash2 className="h-3.5 w-3.5" />
              删除归档记录
            </Button>
          ) : (
            <ConfirmButton
              size="sm"
              variant="destructive"
              confirmLabel="确认删除?"
              onConfirm={() => {
                onRequestDelete(task);
              }}
            >
              <Trash2 className="h-3.5 w-3.5" />
              删除记录
            </ConfirmButton>
          )}

          {canRetry && (
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => onRetry(task, true)}
              >
                编辑后重试
              </Button>
              <Button size="sm" onClick={() => onRetry(task, false)}>
                <RotateCcw className="h-3.5 w-3.5" />
                直接重试
              </Button>
            </div>
          )}
        </div>
      </SheetContent>
    </Dialog>
  );
}
