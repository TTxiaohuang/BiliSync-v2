import {
  Archive,
  KeyRound,
  LayoutGrid,
  Monitor,
  Moon,
  Radio,
  Settings,
  ShieldCheck,
  Sun,
  Terminal,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { ActiveTab, ThemeMode } from "@/types/api";

const NEXT_THEME: Record<ThemeMode, ThemeMode> = {
  system: "light",
  light: "dark",
  dark: "system",
};

const THEME_LABEL: Record<ThemeMode, string> = {
  system: "跟随系统",
  light: "暖樱浅色",
  dark: "深靛夜幕",
};

function BrandLogo({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-[#FB7299] to-[#00AEEC] text-white shadow-[0_6px_16px_-6px_rgba(251,114,153,0.7)]",
        className
      )}
    >
      <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" aria-hidden="true">
        <path
          d="M7.5 8.5L10.5 5.8M16.5 8.5L13.5 5.8"
          stroke="currentColor"
          strokeWidth="1.9"
          strokeLinecap="round"
        />
        <rect
          x="4.5"
          y="8.5"
          width="15"
          height="10.5"
          rx="3"
          stroke="currentColor"
          strokeWidth="1.9"
        />
        <circle cx="9.5" cy="13.8" r="1.25" fill="currentColor" />
        <circle cx="14.5" cy="13.8" r="1.25" fill="currentColor" />
      </svg>
    </span>
  );
}

export function AppRail() {
  const activeTab = useAppStore((s) => s.activeTab);
  const setActiveTab = useAppStore((s) => s.setActiveTab);
  const navigateToSettings = useAppStore((s) => s.navigateToSettings);
  const queueCount = useAppStore((s) => s.queue.length);
  const reviewCount = useAppStore(
    (s) => s.queue.reduce((acc, t) => acc + (t.status === "awaiting_review" ? 1 : 0), 0)
  );
  const historyAllCount = useAppStore((s) => s.historyCounts.all);
  const cookies = useAppStore((s) => s.cookies);
  const pot = useAppStore((s) => s.pot);
  const sseDisconnected = useAppStore((s) => s.sseDisconnected);
  const theme = useAppStore((s) => s.theme);
  const setTheme = useAppStore((s) => s.setTheme);
  const logDrawerOpen = useAppStore((s) => s.logDrawerOpen);
  const toggleLogDrawer = useAppStore((s) => s.toggleLogDrawer);
  const errorLogCount = useAppStore(
    (s) =>
      s.logs.reduce(
        (acc, l) => acc + (l.level === "ERROR" || l.level === "CRITICAL" ? 1 : 0),
        0
      )
  );

  const biliOk = Boolean(cookies?.bilibili.exists);
  const potOk = Boolean(pot?.ok);

  const navItems: Array<{
    id: ActiveTab;
    label: string;
    icon: typeof LayoutGrid;
    badge?: number;
    alert?: boolean;
  }> = [
    {
      id: "queue",
      label: "搬运工作台",
      icon: LayoutGrid,
      badge: queueCount,
      alert: reviewCount > 0,
    },
    {
      id: "history",
      label: "发布档案库",
      icon: Archive,
      badge: historyAllCount > 0 ? historyAllCount : undefined,
    },
    {
      id: "settings",
      label: "偏好与设置",
      icon: Settings,
    },
  ];

  const ThemeIcon = theme === "dark" ? Moon : theme === "light" ? Sun : Monitor;

  return (
    <>
      {/* Desktop Left Editorial App Rail */}
      <aside className="hidden md:flex md:w-[74px] lg:w-[224px] shrink-0 flex-col justify-between border-r border-border/80 bg-card/85 backdrop-blur-md sticky top-0 h-screen z-30 select-none">
        <div className="flex flex-col gap-6 p-3 lg:p-4">
          {/* Brand Header */}
          <div className="flex items-center justify-center lg:justify-start gap-2.5 px-1 pt-1">
            <BrandLogo />
            <div className="hidden lg:flex flex-col min-w-0">
              <div className="flex items-center gap-1.5">
                <span className="text-[15px] font-bold tracking-tight text-foreground">BiliSync</span>
                <span className="rounded-full bg-primary/14 px-1.5 py-0.2 text-[10px] font-bold text-primary">
                  v2
                </span>
              </div>
              <span className="text-[11px] text-muted-foreground truncate">YouTube → B站创作台</span>
            </div>
          </div>

          {/* Primary Navigation */}
          <nav className="flex flex-col gap-1.5" aria-label="主导航">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveTab(item.id)}
                  title={item.label}
                  className={cn(
                    "group relative flex items-center justify-center lg:justify-between gap-2.5 rounded-xl px-2.5 lg:px-3.5 py-2.5 text-sm font-medium transition-all cursor-pointer",
                    active
                      ? "bg-primary/12 text-primary shadow-[inset_0_0_0_1px_rgba(251,114,153,0.22)] dark:bg-primary/16"
                      : "text-muted-foreground hover:bg-secondary/80 hover:text-foreground"
                  )}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Icon
                      className={cn(
                        "h-[18px] w-[18px] shrink-0 transition-transform duration-150",
                        active ? "text-primary" : "group-hover:scale-105"
                      )}
                    />
                    <span className="hidden lg:inline truncate">{item.label}</span>
                  </div>

                  <div className="hidden lg:flex items-center gap-1.5">
                    {item.alert && (
                      <span
                        title={`${reviewCount} 条待人工审核`}
                        className="relative flex h-2 w-2"
                      >
                        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-primary opacity-75" />
                        <span className="relative inline-flex h-2 w-2 rounded-full bg-primary" />
                      </span>
                    )}
                    {item.badge !== undefined && (
                      <span
                        className={cn(
                          "num-tabular rounded-full px-2 py-0.5 text-[11px] font-semibold",
                          active
                            ? "bg-primary/18 text-primary"
                            : "bg-secondary text-muted-foreground"
                        )}
                      >
                        {item.badge}
                      </span>
                    )}
                  </div>

                  {/* Compact rail alert dot for md screens */}
                  {item.alert && (
                    <span className="lg:hidden absolute right-2 top-2 flex h-2 w-2">
                      <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-primary opacity-75" />
                      <span className="relative inline-flex h-2 w-2 rounded-full bg-primary" />
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>

        {/* Bottom System Health Dock & Utilities */}
        <div className="flex flex-col gap-2.5 border-t border-border/70 p-3 lg:p-4">
          {/* Live Health Indicators */}
          <div className="flex flex-col gap-1.5 rounded-xl bg-secondary/55 p-2">
            <div className="hidden lg:flex items-center justify-between px-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/80">
              <span>运行健康度</span>
              <span
                className={cn(
                  "inline-flex items-center gap-1 normal-case tracking-normal",
                  sseDisconnected ? "text-red-500" : "text-emerald-600 dark:text-emerald-400"
                )}
              >
                <Radio className="h-3 w-3" />
                {sseDisconnected ? "断开" : "实时"}
              </span>
            </div>

            <button
              type="button"
              onClick={() => navigateToSettings("credentials")}
              title={biliOk ? "B 站登录凭证已配置（点击管理）" : "B 站尚未登录（点击前往扫码）"}
              className="flex items-center justify-center lg:justify-between gap-2 rounded-lg px-1.5 py-1 text-xs transition-colors hover:bg-card/80 cursor-pointer"
            >
              <span className="flex items-center gap-2 min-w-0">
                <KeyRound className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                <span className="hidden lg:inline truncate text-foreground/85">B 站凭证</span>
              </span>
              <span
                className={cn(
                  "h-2 w-2 shrink-0 rounded-full",
                  cookies === null
                    ? "bg-muted-foreground/40"
                    : biliOk
                    ? "bg-emerald-500 shadow-[0_0_8px_rgba(16,185,129,0.65)]"
                    : "bg-amber-500 shadow-[0_0_8px_rgba(245,158,11,0.65)]"
                )}
              />
            </button>

            <button
              type="button"
              onClick={() => navigateToSettings("credentials")}
              title={pot?.message || "查看 PO Token 服务状态"}
              className="flex items-center justify-center lg:justify-between gap-2 rounded-lg px-1.5 py-1 text-xs transition-colors hover:bg-card/80 cursor-pointer"
            >
              <span className="flex items-center gap-2 min-w-0">
                <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                <span className="hidden lg:inline truncate text-foreground/85">PO Token</span>
              </span>
              <span
                className={cn(
                  "h-2 w-2 shrink-0 rounded-full",
                  pot === null
                    ? "bg-muted-foreground/40"
                    : potOk
                    ? "bg-[#00AEEC] shadow-[0_0_8px_rgba(0,174,236,0.65)]"
                    : "bg-amber-500 shadow-[0_0_8px_rgba(245,158,11,0.65)]"
                )}
              />
            </button>
          </div>

          {/* Log Drawer & Theme Controls */}
          <div className="flex flex-col lg:flex-row items-center gap-1.5">
            <button
              type="button"
              onClick={toggleLogDrawer}
              title="切换实时运行日志面板"
              className={cn(
                "relative flex w-full lg:flex-1 items-center justify-center lg:justify-start gap-2 rounded-xl px-2.5 py-2 text-xs font-medium transition-colors cursor-pointer",
                logDrawerOpen
                  ? "bg-cyan/15 text-[#0086B8] dark:text-[#6CD3FA]"
                  : "text-muted-foreground hover:bg-secondary hover:text-foreground"
              )}
            >
              <Terminal className="h-4 w-4 shrink-0" />
              <span className="hidden lg:inline">日志终端</span>
              {errorLogCount > 0 && (
                <span className="num-tabular lg:ml-auto rounded-full bg-red-500/18 px-1.5 py-0 text-[10px] font-bold text-red-600 dark:text-red-400">
                  {errorLogCount}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={() => setTheme(NEXT_THEME[theme])}
              title={`主题：${THEME_LABEL[theme]}（点击切换）`}
              aria-label={`切换主题，当前 ${THEME_LABEL[theme]}`}
              className="flex h-8 w-full lg:w-8 shrink-0 items-center justify-center rounded-xl text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground cursor-pointer"
            >
              <ThemeIcon className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>

      {/* Mobile Compact Top Header (< md) */}
      <header className="md:hidden sticky top-0 z-30 border-b border-border/80 bg-card/90 backdrop-blur-md">
        <div className="flex h-14 items-center justify-between gap-2 px-3.5">
          <div className="flex items-center gap-2">
            <BrandLogo className="h-8 w-8 rounded-lg" />
            <span className="text-sm font-bold tracking-tight">BiliSync</span>
          </div>

          <nav className="flex items-center gap-1 rounded-xl bg-secondary/75 p-1" aria-label="移动导航">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveTab(item.id)}
                  className={cn(
                    "relative inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-all cursor-pointer",
                    active ? "bg-card text-primary shadow-2xs" : "text-muted-foreground"
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{item.id === "queue" ? "队列" : item.id === "history" ? "档案" : "设置"}</span>
                  {item.alert && (
                    <span className="h-1.5 w-1.5 rounded-full bg-primary" />
                  )}
                </button>
              );
            })}
          </nav>

          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={toggleLogDrawer}
              className={cn(
                "relative flex h-8 w-8 items-center justify-center rounded-lg cursor-pointer",
                logDrawerOpen ? "bg-cyan/15 text-cyan" : "text-muted-foreground"
              )}
              aria-label="切换日志"
            >
              <Terminal className="h-4 w-4" />
              {errorLogCount > 0 && (
                <span className="absolute right-1 top-1 h-2 w-2 rounded-full bg-red-500" />
              )}
            </button>
            <button
              type="button"
              onClick={() => setTheme(NEXT_THEME[theme])}
              className="flex h-8 w-8 items-center justify-center rounded-lg text-muted-foreground cursor-pointer"
              aria-label="切换主题"
            >
              <ThemeIcon className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>
    </>
  );
}
