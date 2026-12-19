import { AlertTriangle, Loader2, Play, Wrench } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";

interface AlertBannerProps {
  compact?: boolean;
}

export function AlertBanner({ compact = false }: AlertBannerProps) {
  const paused = useAppStore((s) => s.worker.paused);
  const pauseReason = useAppStore((s) => s.worker.pause_reason);
  const pauseToggling = useAppStore((s) => s.pauseToggling);
  const toggleQueuePause = useAppStore((s) => s.toggleQueuePause);
  const navigateToSettings = useAppStore((s) => s.navigateToSettings);

  if (!paused || !pauseReason) return null;

  const handleResume = async () => {
    try {
      const next = await toggleQueuePause(false);
      if (next) toast.success("队列已恢复运行");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "恢复失败");
    }
  };

  return (
    <div
      className={cn(
        "flex shrink-0 flex-wrap items-center justify-between gap-2.5 rounded-2xl border border-red-400/35 bg-red-500/8 text-red-900 dark:border-red-500/30 dark:bg-red-500/12 dark:text-red-200",
        compact ? "px-3.5 py-2" : "mb-4 px-4 py-3"
      )}
    >
      <div className="flex min-w-0 items-center gap-2.5 text-sm">
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-red-500/15 text-red-600 dark:text-red-400">
          <AlertTriangle className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0">
          <span className="mr-2 text-xs font-semibold uppercase tracking-wide opacity-80">
            队列已暂停
          </span>
          <span className="text-xs sm:text-sm">{pauseReason}</span>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <Button
          size={compact ? "xs" : "sm"}
          variant="outline"
          onClick={() =>
            navigateToSettings(pauseReason.includes("AI 接口") ? "ai" : "credentials")
          }
        >
          <Wrench className="h-3.5 w-3.5" />
          检查设置 / Cookies
        </Button>
        <Button size={compact ? "xs" : "sm"} disabled={pauseToggling} onClick={handleResume}>
          {pauseToggling ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Play className="h-3.5 w-3.5" />
          )}
          {pauseToggling ? "恢复中..." : "恢复队列"}
        </Button>
      </div>
    </div>
  );
}
