import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  FileUp,
  KeyRound,
  Play,
  QrCode,
  RefreshCw,
  ShieldCheck,
  Square,
  Upload,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/store/useAppStore";
import type { CookieStatus } from "@/types/api";

function formatCookieMeta(c?: CookieStatus): string {
  if (!c) return "检查中...";
  if (!c.exists) return "尚未导入文件";
  const refreshHint =
    c.kind === "bilibili"
      ? c.has_refresh_token
        ? " · 支持自动续期"
        : " · 无自动续期令牌"
      : "";
  return `${c.filename}（${c.size_bytes ?? 0} B${refreshHint} · 更新于 ${(c.updated_at ?? "").replace("T", " ")}）`;
}

export function CredentialsCard() {
  const cookies = useAppStore((s) => s.cookies);
  const pot = useAppStore((s) => s.pot);
  const loadCookies = useAppStore((s) => s.loadCookies);
  const loadPotStatus = useAppStore((s) => s.loadPotStatus);

  const biliFileRef = useRef<HTMLInputElement>(null);
  const ytFileRef = useRef<HTMLInputElement>(null);

  const [biliTest, setBiliTest] = useState<{ ok?: boolean; text: string } | null>(null);
  const [ytTest, setYtTest] = useState<{ ok?: boolean; text: string } | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [dragKind, setDragKind] = useState<"bilibili" | "youtube" | null>(null);

  // QR Login Modal state
  const [qrOpen, setQrOpen] = useState(false);
  const [qrImg, setQrImg] = useState("");
  const [qrStatus, setQrStatus] = useState<{
    tone: "muted" | "ok" | "warn" | "danger";
    text: string;
  }>({
    tone: "muted",
    text: "",
  });
  const qrSessionRef = useRef<string | null>(null);
  const qrTimerRef = useRef<number | null>(null);

  const stopQrPolling = useCallback((cancelRemote = false) => {
    if (qrTimerRef.current !== null) {
      window.clearTimeout(qrTimerRef.current);
      qrTimerRef.current = null;
    }
    if (cancelRemote && qrSessionRef.current) {
      api.cancelBiliQr(qrSessionRef.current).catch(() => {});
    }
    qrSessionRef.current = null;
  }, []);

  useEffect(() => () => stopQrPolling(true), [stopQrPolling]);

  const startQrLogin = async () => {
    stopQrPolling(true);
    setQrOpen(true);
    setQrImg("");
    setQrStatus({ tone: "muted", text: "正在生成 B 站登录二维码..." });

    try {
      const res = await api.startBiliQr();
      const sid = res.session_id;
      qrSessionRef.current = sid;
      setQrImg(res.qr_data_url);
      setQrStatus({ tone: "muted", text: res.message || "请使用手机 B 站客户端扫码登录" });

      const pollOnce = async () => {
        if (qrSessionRef.current !== sid) return;
        try {
          const poll = await api.pollBiliQr(sid);
          if (qrSessionRef.current !== sid) return;
          if (poll.state === "scan") {
            setQrStatus({ tone: "muted", text: poll.message || "等待手机扫码..." });
            qrTimerRef.current = window.setTimeout(pollOnce, 2000);
          } else if (poll.state === "confirm") {
            setQrStatus({ tone: "warn", text: poll.message || "已扫码，请在手机端确认登录" });
            qrTimerRef.current = window.setTimeout(pollOnce, 2000);
          } else if (poll.state === "done") {
            stopQrPolling(false);
            setQrOpen(false);
            const msg = poll.message || "B 站扫码登录成功";
            setBiliTest({ ok: true, text: msg });
            toast.success(msg);
            await loadCookies();
          } else {
            stopQrPolling(false);
            setQrStatus({ tone: "danger", text: poll.error || "二维码已过期，请点击刷新" });
          }
        } catch (err) {
          if (qrSessionRef.current !== sid) return;
          stopQrPolling(false);
          setQrStatus({
            tone: "danger",
            text: err instanceof Error ? err.message : "轮询失败",
          });
        }
      };

      qrTimerRef.current = window.setTimeout(pollOnce, 2000);
    } catch (err) {
      setQrStatus({
        tone: "danger",
        text: err instanceof Error ? err.message : "生成二维码失败",
      });
    }
  };

  const handleUploadCookie = async (kind: "bilibili" | "youtube", file?: File) => {
    if (!file) return;
    try {
      await api.uploadCookie(kind, file);
      toast.success(`${kind === "bilibili" ? "B 站" : "YouTube"} Cookies 已导入`);
      if (kind === "bilibili") setBiliTest(null);
      else setYtTest(null);
      await loadCookies();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "导入失败");
    }
  };

  const makeDropHandlers = (kind: "bilibili" | "youtube") => ({
    onDragOver: (e: React.DragEvent) => {
      e.preventDefault();
      setDragKind(kind);
    },
    onDragLeave: (e: React.DragEvent) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
        setDragKind((curr) => (curr === kind ? null : curr));
      }
    },
    onDrop: (e: React.DragEvent) => {
      e.preventDefault();
      setDragKind(null);
      const file = e.dataTransfer.files?.[0];
      if (file) handleUploadCookie(kind, file);
    },
  });

  const handleTestCookie = async (kind: "bilibili" | "youtube") => {
    const setter = kind === "bilibili" ? setBiliTest : setYtTest;
    setBusyAction(`test-${kind}`);
    setter({ text: "检测中..." });
    try {
      const res = await api.testCookie(kind);
      setter({
        ok: res.ok,
        text: res.ok ? res.message || "登录态有效" : res.error || "检测失败",
      });
    } catch (err) {
      setter({ ok: false, text: err instanceof Error ? err.message : "检测失败" });
    } finally {
      setBusyAction(null);
    }
  };

  const handleRefreshBili = async () => {
    setBusyAction("refresh-bili");
    try {
      const res = await api.refreshBilibiliCookie();
      if (!res.ok) {
        setBiliTest({ ok: false, text: res.error || "续期失败" });
        toast.error(res.error || "续期失败");
      } else if (res.refreshed) {
        setBiliTest({ ok: true, text: "B 站 Cookies 已成功续期并保存" });
        toast.success("B 站 Cookies 已续期");
        await loadCookies();
      } else {
        const map: Record<string, string> = {
          still_fresh: "当前登录态依然新鲜，暂无需续期",
          no_refresh_token: "缺少 ac_time_value（建议使用扫码登录以获取自动续期令牌）",
          missing: "尚未导入 B 站 Cookies",
          incomplete: "B 站 Cookies 缺少必要字段",
        };
        const msg = map[res.reason || ""] || "检查完成，无需续期";
        setBiliTest({ ok: true, text: msg });
        toast.info(msg);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "续期检查失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handlePotAction = async (action: "check" | "start" | "stop") => {
    setBusyAction(`pot-${action}`);
    try {
      if (action === "start") {
        await api.startPot();
        toast.success("已触发启动 PO Token 本地服务");
      } else if (action === "stop") {
        await api.stopPot();
        toast.info("已停止托管的 PO Token 服务");
      }
      await loadPotStatus();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "操作失败");
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-primary" />
            <CardTitle>账号凭证与连接状态</CardTitle>
          </div>
          <span className="text-[11px] text-muted-foreground">
            支持直接拖入 Cookies 文件（.txt / .json）
          </span>
        </CardHeader>

        <CardContent className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* Bilibili Credentials Card with Dropzone */}
          <div
            {...makeDropHandlers("bilibili")}
            className={cn(
              "relative flex flex-col justify-between gap-4 rounded-2xl border p-4 transition-all",
              dragKind === "bilibili"
                ? "border-primary bg-primary/8 ring-2 ring-primary/25"
                : "border-border/85 bg-background/60"
            )}
          >
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-sm font-semibold">
                  <span>B 站登录凭证</span>
                  <Badge variant={cookies?.bilibili.exists ? "ok" : "warn"} dot>
                    {cookies?.bilibili.exists ? "已就绪" : "未登录"}
                  </Badge>
                </div>
                <span className="text-[11px] text-primary font-medium">推荐扫码 · 自动续期</span>
              </div>
              <p className="text-xs leading-relaxed text-muted-foreground">
                {formatCookieMeta(cookies?.bilibili)}
              </p>
            </div>

            {dragKind === "bilibili" && (
              <div className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-primary bg-card/90 py-4 text-xs font-medium text-primary">
                <FileUp className="h-4 w-4" />
                松手导入 B 站 Cookies 文件
              </div>
            )}

            <div className="space-y-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <Button size="sm" onClick={startQrLogin}>
                  <QrCode className="h-3.5 w-3.5" />
                  扫码登录
                </Button>
                <input
                  ref={biliFileRef}
                  type="file"
                  accept=".txt,.json"
                  className="hidden"
                  onChange={(e) => {
                    handleUploadCookie("bilibili", e.target.files?.[0]);
                    e.target.value = "";
                  }}
                />
                <Button size="sm" variant="outline" onClick={() => biliFileRef.current?.click()}>
                  <Upload className="h-3.5 w-3.5" />
                  导入文件
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busyAction === "test-bilibili"}
                  onClick={() => handleTestCookie("bilibili")}
                >
                  <ShieldCheck className="h-3.5 w-3.5" />
                  检测
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busyAction === "refresh-bili"}
                  onClick={handleRefreshBili}
                  title="手动检查并刷新 B 站 Cookie"
                >
                  <RefreshCw
                    className={cn("h-3.5 w-3.5", busyAction === "refresh-bili" && "animate-spin")}
                  />
                  续期
                </Button>
              </div>

              {biliTest && (
                <div
                  className={cn(
                    "flex items-center gap-1.5 rounded-xl px-3 py-2 text-xs",
                    biliTest.ok === true &&
                      "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
                    biliTest.ok === false && "bg-red-500/10 text-red-700 dark:text-red-300",
                    biliTest.ok === undefined && "bg-secondary text-muted-foreground"
                  )}
                >
                  {biliTest.ok === true && <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />}
                  {biliTest.ok === false && <XCircle className="h-3.5 w-3.5 shrink-0" />}
                  <span>{biliTest.text}</span>
                </div>
              )}
            </div>
          </div>

          {/* YouTube Cookies Card with Dropzone */}
          <div
            {...makeDropHandlers("youtube")}
            className={cn(
              "relative flex flex-col justify-between gap-4 rounded-2xl border p-4 transition-all",
              dragKind === "youtube"
                ? "border-cyan bg-cyan/8 ring-2 ring-cyan/25"
                : "border-border/85 bg-background/60"
            )}
          >
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-sm font-semibold">
                  <span>YouTube Cookies</span>
                  <Badge variant={cookies?.youtube.exists ? "cyan" : "muted"} dot>
                    {cookies?.youtube.exists ? "已导入" : "可选"}
                  </Badge>
                </div>
                <span className="text-[11px] text-muted-foreground">公开视频可免 Cookie</span>
              </div>
              <p className="text-xs leading-relaxed text-muted-foreground">
                {formatCookieMeta(cookies?.youtube)}
              </p>
            </div>

            {dragKind === "youtube" && (
              <div className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-cyan bg-card/90 py-4 text-xs font-medium text-cyan">
                <FileUp className="h-4 w-4" />
                松手导入 YouTube Cookies 文件
              </div>
            )}

            <div className="space-y-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <input
                  ref={ytFileRef}
                  type="file"
                  accept=".txt"
                  className="hidden"
                  onChange={(e) => {
                    handleUploadCookie("youtube", e.target.files?.[0]);
                    e.target.value = "";
                  }}
                />
                <Button size="sm" variant="softCyan" onClick={() => ytFileRef.current?.click()}>
                  <Upload className="h-3.5 w-3.5" />
                  导入 Cookies
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busyAction === "test-youtube"}
                  onClick={() => handleTestCookie("youtube")}
                >
                  <ShieldCheck className="h-3.5 w-3.5" />
                  检测文件
                </Button>
              </div>

              {ytTest && (
                <div
                  className={cn(
                    "flex items-center gap-1.5 rounded-xl px-3 py-2 text-xs",
                    ytTest.ok === true &&
                      "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
                    ytTest.ok === false && "bg-red-500/10 text-red-700 dark:text-red-300",
                    ytTest.ok === undefined && "bg-secondary text-muted-foreground"
                  )}
                >
                  {ytTest.ok === true && <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />}
                  {ytTest.ok === false && <XCircle className="h-3.5 w-3.5 shrink-0" />}
                  <span>{ytTest.text}</span>
                </div>
              )}
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Dedicated PO Token Service Card */}
      <Card>
        <CardContent className="flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold">PO Token 本地签名服务</span>
              <Badge variant={pot?.ok ? "cyan" : "warn"} dot pulse={Boolean(pot?.ok)}>
                {pot ? (pot.ok ? "运行就绪" : "未运行 / 异常") : "检查中..."}
              </Badge>
            </div>
            <p className="text-xs text-muted-foreground">
              {pot?.message ?? "正在检查本地 bgutil-pot 服务状态..."}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={busyAction === "pot-check"}
              onClick={() => handlePotAction("check")}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", busyAction === "pot-check" && "animate-spin")} />
              刷新状态
            </Button>
            <Button
              size="sm"
              variant="softCyan"
              disabled={busyAction === "pot-start"}
              onClick={() => handlePotAction("start")}
            >
              <Play className="h-3.5 w-3.5" />
              启动服务
            </Button>
            {pot?.managed && (
              <Button
                size="sm"
                variant="ghost"
                disabled={busyAction === "pot-stop"}
                onClick={() => handlePotAction("stop")}
              >
                <Square className="h-3.5 w-3.5" />
                停止托管
              </Button>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Centered Bilibili QR Login Dialog Modal */}
      <Dialog
        open={qrOpen}
        onOpenChange={(open) => {
          if (!open) {
            stopQrPolling(true);
            setQrOpen(false);
          }
        }}
      >
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <QrCode className="h-4 w-4 text-primary" />
              手机 B 站扫码登录
            </DialogTitle>
            <DialogDescription>
              使用哔哩哔哩 App 扫一扫即可完成授权，并自动获取长效自动续期令牌。
            </DialogDescription>
          </DialogHeader>

          <div className="flex flex-col items-center gap-4 py-2">
            <div className="flex h-48 w-48 items-center justify-center overflow-hidden rounded-2xl border-2 border-primary/25 bg-white p-2.5 shadow-sm">
              {qrImg ? (
                <img src={qrImg} alt="B 站登录二维码" className="h-full w-full object-contain" />
              ) : (
                <RefreshCw className="h-6 w-6 animate-spin text-primary" />
              )}
            </div>

            <p
              className={cn(
                "text-center text-xs font-medium",
                qrStatus.tone === "warn" && "text-amber-600 dark:text-amber-400",
                qrStatus.tone === "danger" && "text-red-600 dark:text-red-400",
                qrStatus.tone === "muted" && "text-muted-foreground"
              )}
            >
              {qrStatus.text}
            </p>

            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" onClick={startQrLogin}>
                <RefreshCw className="h-3.5 w-3.5" />
                刷新二维码
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  stopQrPolling(true);
                  setQrOpen(false);
                }}
              >
                取消
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
