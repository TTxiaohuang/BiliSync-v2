import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { Toaster, toast } from "sonner";
import { AppRail } from "@/components/layout/AppRail";
import { AlertBanner } from "@/components/layout/GlobalBanners";
import { QueueTab } from "@/components/queue/QueueTab";
import { useReviewAttention } from "@/hooks/useReviewAttention";
import { cn } from "@/lib/utils";
import { applyThemeClass, useAppStore } from "@/store/useAppStore";

const HistoryTab = lazy(() =>
  import("@/components/history/HistoryTab").then((m) => ({ default: m.HistoryTab }))
);
const SettingsTab = lazy(() =>
  import("@/components/settings/SettingsTab").then((m) => ({ default: m.SettingsTab }))
);
const LogDrawer = lazy(() =>
  import("@/components/layout/LogDrawer").then((m) => ({ default: m.LogDrawer }))
);

function TabFallback() {
  return (
    <div className="flex min-h-[260px] items-center justify-center gap-2 text-xs text-muted-foreground">
      <Loader2 className="h-4 w-4 animate-spin text-primary" />
      <span>正在加载视图...</span>
    </div>
  );
}

export function App() {
  const activeTab = useAppStore((s) => s.activeTab);
  const setActiveTab = useAppStore((s) => s.setActiveTab);
  const theme = useAppStore((s) => s.theme);
  const headReviewId = useAppStore(
    (s) => s.queue.find((t) => t.status === "awaiting_review")?.id ?? null
  );
  const headReviewTitle = useAppStore((s) => {
    const t = s.queue.find((item) => item.status === "awaiting_review");
    return t ? t.review_title || t.original_title || t.url : "";
  });
  const logDrawerOpen = useAppStore((s) => s.logDrawerOpen);
  const logDrawerHeight = useAppStore((s) => s.logDrawerHeight);
  const boot = useAppStore((s) => s.boot);
  const connectSSE = useAppStore((s) => s.connectSSE);

  const [historyMounted, setHistoryMounted] = useState(false);

  useEffect(() => {
    if (activeTab === "history" && !historyMounted) {
      setHistoryMounted(true);
    }
  }, [activeTab, historyMounted]);

  const focusQueue = useCallback(() => setActiveTab("queue"), [setActiveTab]);
  useReviewAttention(headReviewId, headReviewTitle, activeTab, focusQueue);

  useEffect(() => {
    let disposed = false;
    const cleanupSSE = connectSSE();
    boot().catch((err) => {
      if (!disposed) {
        toast.error(`初始化失败：${err instanceof Error ? err.message : String(err)}`);
      }
    });
    return () => {
      disposed = true;
      cleanupSSE();
    };
  }, [boot, connectSSE]);

  useEffect(() => {
    applyThemeClass(theme);
    if (theme !== "system" || !window.matchMedia) return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const listener = () => applyThemeClass("system");
    mq.addEventListener("change", listener);
    return () => mq.removeEventListener("change", listener);
  }, [theme]);

  const isQueueTab = activeTab === "queue";
  const isHistoryTab = activeTab === "history";
  const isSettingsTab = activeTab === "settings";

  return (
    <div className="editorial-canvas flex min-h-screen flex-col text-foreground md:h-screen md:flex-row md:overflow-hidden">
      <AppRail />

      <div className="flex min-h-0 min-w-0 flex-1 flex-col md:h-screen md:overflow-hidden">
        {/* Queue Workbench (kept mounted for instant tab switching) */}
        <main
          className={cn(
            "flex min-h-0 flex-1 flex-col px-3.5 py-3 sm:px-5 md:overflow-hidden",
            !isQueueTab && "hidden"
          )}
        >
          <div className="mx-auto flex min-h-0 w-full max-w-[1680px] flex-1 flex-col gap-3">
            <AlertBanner compact />
            <QueueTab />
          </div>
          {logDrawerOpen && (
            <div className="shrink-0 md:hidden" style={{ height: logDrawerHeight + 60 }} />
          )}
        </main>

        {/* Archive Tab (lazy-mounted on first visit, then kept alive to preserve scroll & cards) */}
        {historyMounted && (
          <div className={cn("min-h-0 flex-1 overflow-y-auto", !isHistoryTab && "hidden")}>
            <main className="mx-auto max-w-[1520px] px-4 py-5 sm:px-6 lg:px-8">
              <AlertBanner />
              <Suspense fallback={<TabFallback />}>
                <HistoryTab />
              </Suspense>
              {logDrawerOpen && (
                <div className="md:hidden" style={{ height: logDrawerHeight + 60 }} />
              )}
            </main>
          </div>
        )}

        {/* Settings Tab (lazy-loaded on demand) */}
        {isSettingsTab && (
          <div className="min-h-0 flex-1 overflow-y-auto">
            <main className="mx-auto max-w-[1520px] px-4 py-5 sm:px-6 lg:px-8">
              <AlertBanner />
              <Suspense fallback={<TabFallback />}>
                <SettingsTab />
              </Suspense>
              {logDrawerOpen && (
                <div className="md:hidden" style={{ height: logDrawerHeight + 60 }} />
              )}
            </main>
          </div>
        )}

        {logDrawerOpen && (
          <Suspense fallback={null}>
            <LogDrawer />
          </Suspense>
        )}
      </div>

      <Toaster
        position="top-center"
        offset={12}
        richColors
        theme={theme === "system" ? "system" : theme}
      />
    </div>
  );
}
