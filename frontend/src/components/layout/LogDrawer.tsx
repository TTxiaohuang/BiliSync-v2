import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownToLine,
  Copy,
  GripHorizontal,
  RefreshCw,
  Search,
  Terminal,
  Trash2,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";

type LevelFilter = "ALL" | "WARNING" | "ERROR";

const LEVEL_COLORS: Record<string, string> = {
  DEBUG: "text-slate-400",
  INFO: "text-[#38BDF8]",
  WARNING: "text-amber-400",
  ERROR: "text-[#FF7CA3]",
  CRITICAL: "text-red-400 font-bold",
};

export function LogDrawer() {
  const open = useAppStore((s) => s.logDrawerOpen);
  const setOpen = useAppStore((s) => s.setLogDrawerOpen);
  const height = useAppStore((s) => s.logDrawerHeight);
  const setHeight = useAppStore((s) => s.setLogDrawerHeight);
  const logs = useAppStore((s) => s.logs);
  const clearLogs = useAppStore((s) => s.clearLogs);
  const loadLogs = useAppStore((s) => s.loadLogs);

  const [levelFilter, setLevelFilter] = useState<LevelFilter>("ALL");
  const [keyword, setKeyword] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);
  const [dragging, setDragging] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);

  const filtered = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return logs.filter((l) => {
      if (levelFilter === "WARNING" && !["WARNING", "ERROR", "CRITICAL"].includes(l.level)) {
        return false;
      }
      if (levelFilter === "ERROR" && !["ERROR", "CRITICAL"].includes(l.level)) {
        return false;
      }
      if (q) {
        return (
          l.message.toLowerCase().includes(q) ||
          l.logger.toLowerCase().includes(q) ||
          l.level.toLowerCase().includes(q)
        );
      }
      return true;
    });
  }, [logs, levelFilter, keyword]);

  useEffect(() => {
    if (!open || !autoScroll || !bodyRef.current) return;
    bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
  }, [open, autoScroll, filtered.length]);

  useEffect(() => {
    if (!dragging) return;
    const onMove = (e: MouseEvent) => {
      const next = window.innerHeight - e.clientY - 42;
      setHeight(next);
    };
    const onUp = () => setDragging(false);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    document.body.style.userSelect = "none";
    document.body.style.cursor = "ns-resize";
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
    };
  }, [dragging, setHeight]);

  if (!open) return null;

  const handleCopyErrors = async () => {
    const errs = logs.filter((l) => ["WARNING", "ERROR", "CRITICAL"].includes(l.level));
    const list = errs.length > 0 ? errs : filtered;
    if (list.length === 0) {
      toast.info("当前没有可复制的日志");
      return;
    }
    const text = list.map((e) => `${e.ts} [${e.level}] ${e.logger}: ${e.message}`).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`已复制 ${list.length} 条${errs.length > 0 ? "告警/错误" : ""}日志`);
    } catch {
      toast.error("复制到剪贴板失败");
    }
  };

  return (
    <div className="fixed inset-x-0 bottom-0 z-40 shrink-0 border-t border-border/80 bg-[#121520]/96 text-slate-100 shadow-[0_-12px_36px_-10px_rgba(0,0,0,0.45)] backdrop-blur-md md:static md:inset-auto md:z-20">
      {/* Drag Resize Handle */}
      <div
        role="separator"
        aria-orientation="horizontal"
        title="按住上下拖拽调节日志面板高度"
        onMouseDown={() => setDragging(true)}
        className="flex h-3 w-full cursor-ns-resize items-center justify-center border-b border-white/5 bg-white/[0.02] hover:bg-primary/20 transition-colors"
      >
        <GripHorizontal className="h-3 w-5 text-slate-500" />
      </div>

      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/10 px-4 py-2">
        <div className="flex items-center gap-2 text-xs font-medium text-slate-200">
          <Terminal className="h-3.5 w-3.5 text-[#23ADE5]" />
          <span>实时运行终端</span>
          <span className="num-tabular rounded-full bg-white/10 px-2 py-0.5 text-[11px] text-slate-300">
            {filtered.length} 条
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* Keyword Search */}
          <div className="relative w-40 sm:w-52">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-400" />
            <input
              type="text"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="过滤关键词 / logger..."
              className="h-6 w-full rounded-lg border border-white/10 bg-white/5 pl-6.5 pr-6 text-[11px] text-slate-100 placeholder:text-slate-500 focus:border-[#23ADE5]/60 focus:outline-none"
            />
            {keyword && (
              <button
                type="button"
                onClick={() => setKeyword("")}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-white cursor-pointer"
                aria-label="清空日志搜索"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          <div className="flex items-center rounded-lg bg-white/5 p-0.5">
            {(["ALL", "WARNING", "ERROR"] as LevelFilter[]).map((lv) => (
              <button
                key={lv}
                type="button"
                onClick={() => setLevelFilter(lv)}
                className={cn(
                  "rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors cursor-pointer",
                  levelFilter === lv
                    ? "bg-[#23ADE5]/22 text-[#6CD3FA]"
                    : "text-slate-400 hover:text-slate-200"
                )}
              >
                {lv === "ALL" ? "全部" : lv === "WARNING" ? "警告+" : "仅错误"}
              </button>
            ))}
          </div>

          <Button
            size="xs"
            variant="ghost"
            className={cn(
              "h-6 px-2 text-[11px] text-slate-300 hover:bg-white/10 hover:text-white",
              autoScroll && "bg-white/10 text-[#6CD3FA]"
            )}
            onClick={() => setAutoScroll((v) => !v)}
            title="自动滚动到最新日志"
          >
            <ArrowDownToLine className="h-3 w-3" />
            滚底
          </Button>
          <Button
            size="xs"
            variant="ghost"
            className="h-6 px-2 text-[11px] text-slate-300 hover:bg-white/10 hover:text-white"
            onClick={handleCopyErrors}
            title="复制告警/错误日志"
          >
            <Copy className="h-3 w-3" />
            复制
          </Button>
          <Button
            size="xs"
            variant="ghost"
            className="h-6 px-1.5 text-slate-300 hover:bg-white/10 hover:text-white"
            onClick={() => loadLogs().catch(() => {})}
            title="重新拉取日志缓冲"
          >
            <RefreshCw className="h-3 w-3" />
          </Button>
          <Button
            size="xs"
            variant="ghost"
            className="h-6 px-1.5 text-slate-300 hover:bg-white/10 hover:text-white"
            onClick={clearLogs}
            title="清空当前视图"
          >
            <Trash2 className="h-3 w-3" />
          </Button>
          <Button
            size="xs"
            variant="ghost"
            className="h-6 px-1.5 text-slate-400 hover:bg-white/10 hover:text-white"
            onClick={() => setOpen(false)}
            aria-label="关闭日志抽屉"
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      {/* Log Stream Body */}
      <div
        ref={bodyRef}
        style={{ height }}
        className="overflow-y-auto px-4 py-2.5 font-mono text-xs leading-5"
      >
        {filtered.length === 0 ? (
          <div className="flex h-full items-center justify-center text-center text-slate-500">
            {keyword
              ? "没有匹配该关键词的日志条目"
              : "暂无匹配日志（yt-dlp 降级、B 站线路测速与错误告警将实时推送至此）"}
          </div>
        ) : (
          filtered.map((entry) => (
            <div
              key={`${entry.id}-${entry.ts}`}
              className="flex gap-2.5 break-all rounded px-1.5 py-0.5 hover:bg-white/[0.04]"
            >
              <span className="num-tabular shrink-0 text-slate-500">{entry.ts}</span>
              <span
                className={cn(
                  "w-16 shrink-0 font-semibold",
                  LEVEL_COLORS[entry.level] ?? "text-slate-300"
                )}
              >
                [{entry.level}]
              </span>
              <span className="hidden shrink-0 text-slate-500 md:inline">{entry.logger}:</span>
              <span className="text-slate-200">{entry.message}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
