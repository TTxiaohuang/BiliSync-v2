import { CheckCircle2, Eye, Hash, Play, Tv } from "lucide-react";
import { VideoThumb } from "@/components/ui/VideoThumb";
import { cn } from "@/lib/utils";

interface BiliCardPreviewProps {
  thumbnailUrl?: string | null;
  title: string;
  description: string;
  tags: string[];
  categoryLabel: string;
}

export function BiliCardPreview({
  thumbnailUrl,
  title,
  description,
  tags,
  categoryLabel,
}: BiliCardPreviewProps) {
  const titleLen = title.trim().length;
  const isGoldenTitle = titleLen > 0 && titleLen <= 32;
  const hasTags = tags.length > 0;

  return (
    <div className="flex flex-col gap-3 rounded-2xl border border-border/80 bg-secondary/35 p-3.5">
      <div className="flex items-center justify-between text-xs">
        <span className="inline-flex items-center gap-1.5 font-semibold text-foreground/85">
          <Tv className="h-3.5 w-3.5 text-primary" />
          B 站首页效果预览
        </span>
        <span className="text-[11px] text-muted-foreground">双行截断实时模拟</span>
      </div>

      {/* Authentic Bilibili Feed Card Mockup */}
      <div className="group overflow-hidden rounded-xl border border-border/80 bg-card shadow-xs">
        <VideoThumb url={thumbnailUrl} alt={title || "预览封面"} size="full" className="w-full rounded-none border-0">
          {/* Bottom gradient scrim */}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-center justify-between bg-gradient-to-t from-black/75 via-black/30 to-transparent px-2.5 pb-2 pt-6 text-[10px] font-medium text-white">
            <span className="inline-flex items-center gap-1">
              <Play className="h-2.5 w-2.5 fill-current" />
              待投稿预览
            </span>
            <span className="rounded bg-black/65 px-1.5 py-0.5">
              {categoryLabel || "未选分区"}
            </span>
          </div>
        </VideoThumb>

        <div className="space-y-2 p-3">
          <h4
            className="line-clamp-2 min-h-[2.6em] break-words text-[13.5px] font-semibold leading-[1.35] text-foreground"
            title={title}
          >
            {title.trim() || "（尚未填写投稿标题）"}
          </h4>

          <div className="flex items-center justify-between text-[11px] text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <span className="inline-flex h-4 w-4 items-center justify-center rounded-sm border border-primary/40 text-[9px] font-bold text-primary">
                UP
              </span>
              <span>你的 B 站账号</span>
            </span>
            <span>即将投稿</span>
          </div>

          {tags.length > 0 && (
            <div className="flex flex-wrap gap-1 pt-0.5">
              {tags.slice(0, 4).map((tag, i) => (
                <span
                  key={`${tag}-${i}`}
                  className="inline-flex items-center gap-0.5 rounded-md bg-secondary px-1.5 py-0.5 text-[10px] text-muted-foreground"
                >
                  <Hash className="h-2.5 w-2.5 opacity-60" />
                  {tag}
                </span>
              ))}
              {tags.length > 4 && (
                <span className="num-tabular rounded-md bg-secondary px-1.5 py-0.5 text-[10px] text-muted-foreground">
                  +{tags.length - 4}
                </span>
              )}
            </div>
          )}

          {description.trim() && (
            <p className="line-clamp-2 border-t border-border/60 pt-2 text-[11px] leading-relaxed text-muted-foreground">
              {description.trim()}
            </p>
          )}
        </div>
      </div>

      {/* Quick Editorial Quality Checklist */}
      <div className="space-y-1.5 rounded-xl bg-card/75 px-3 py-2.5 text-[11px] text-muted-foreground">
        <div className="flex items-center justify-between">
          <span className="inline-flex items-center gap-1.5">
            <Eye className="h-3.5 w-3.5 text-cyan" />
            首屏标题完整度
          </span>
          <span
            className={cn(
              "num-tabular font-medium",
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
              ? `极佳 (${titleLen}字)`
              : `超双行可能截断 (${titleLen}字)`}
          </span>
        </div>

        <div className="flex items-center justify-between">
          <span className="inline-flex items-center gap-1.5">
            <CheckCircle2 className="h-3.5 w-3.5 text-primary" />
            标签覆盖
          </span>
          <span
            className={cn(
              "num-tabular font-medium",
              hasTags ? "text-emerald-600 dark:text-emerald-400" : "text-amber-600 dark:text-amber-400"
            )}
          >
            {hasTags ? `${tags.length} / 10 个` : "建议至少 1 个"}
          </span>
        </div>
      </div>
    </div>
  );
}
