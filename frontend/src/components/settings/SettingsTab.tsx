import * as Collapsible from "@radix-ui/react-collapsible";
import { useEffect, useMemo, useState } from "react";
import {
  Bot,
  CheckCircle2,
  ChevronDown,
  FileCode2,
  Globe,
  HardDrive,
  KeyRound,
  Loader2,
  Plus,
  RotateCcw,
  Save,
  ShieldAlert,
  Sparkles,
  Trash2,
  Undo2,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { CategoryCombobox } from "@/components/queue/CategoryCombobox";
import { CredentialsCard } from "@/components/settings/CredentialsCard";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmButton } from "@/components/ui/confirm-button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";
import {
  UPLOAD_LINE_OPTIONS,
  YOUTUBE_COOKIE_MODES,
  YOUTUBE_QUALITY_OPTIONS,
} from "@/lib/constants";
import { cn } from "@/lib/utils";
import { type SettingsSection, useAppStore } from "@/store/useAppStore";
import type { AppSettings, RamdiskCheckResponse } from "@/types/api";
import { SETTINGS_KEYS } from "@/types/settingsKeys";

const REWRITE_VARS = ["{title}", "{description}", "{tags}"] as const;
const TID_VARS = ["{title}", "{description}", "{tags}", "{BILIBILI_TID_TABLE}"] as const;

const SECTIONS: Array<{
  id: SettingsSection;
  label: string;
  desc: string;
  icon: typeof KeyRound;
}> = [
  { id: "credentials", label: "账号与凭证", desc: "B站扫码 · Cookie · PO Token", icon: KeyRound },
  { id: "ai", label: "AI 改写引擎", desc: "服务商 · 模型 · 兜底分区", icon: Bot },
  { id: "network", label: "网络与画质", desc: "代理分流 · 线路 · 画质策略", icon: Globe },
  { id: "workflow", label: "审核与风控", desc: "倒计时 · 冷却 · 内存盘缓存", icon: ShieldAlert },
  { id: "prompts", label: "Prompt 工作室", desc: "改写与分区提示词定制", icon: FileCode2 },
];

function Field({
  label,
  hint,
  className,
  children,
}: {
  label: string;
  hint?: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div className={cn("flex flex-col gap-1.5 text-xs font-medium text-muted-foreground", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-foreground/90 font-semibold">{label}</span>
        {hint && <span className="text-[11px] font-normal text-muted-foreground">{hint}</span>}
      </div>
      {children}
    </div>
  );
}

export function SettingsTab() {
  const meta = useAppStore((s) => s.meta);
  const savedSettings = useAppStore((s) => s.settings);
  const setSettings = useAppStore((s) => s.setSettings);
  const loadPotStatus = useAppStore((s) => s.loadPotStatus);
  const section = useAppStore((s) => s.settingsSection);
  const setSection = useAppStore((s) => s.setSettingsSection);

  const [form, setForm] = useState<AppSettings | null>(savedSettings);
  const [saving, setSaving] = useState(false);
  const [testingAi, setTestingAi] = useState(false);
  const [checkingRamdisk, setCheckingRamdisk] = useState(false);
  const [ramdiskResult, setRamdiskResult] = useState<RamdiskCheckResponse | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [aiTestResult, setAiTestResult] = useState<{
    ok: boolean;
    text: string;
    latencyMs?: number;
  } | null>(null);

  useEffect(() => {
    if (savedSettings) {
      setForm({ ...savedSettings, api_key: "" });
    }
  }, [savedSettings]);

  const isDirty = useMemo(() => {
    if (!form || !savedSettings) return false;
    for (const key of SETTINGS_KEYS) {
      if (key === "api_key") {
        if (form.api_key.trim() !== "") return true;
        continue;
      }
      if (form[key] !== savedSettings[key]) return true;
    }
    return false;
  }, [form, savedSettings]);

  if (!form) {
    return (
      <div className="py-16 text-center text-sm text-muted-foreground">正在加载设置...</div>
    );
  }

  const update = <K extends keyof AppSettings>(key: K, val: AppSettings[K]) => {
    setForm((prev) => (prev ? { ...prev, [key]: val } : prev));
  };

  const handleProviderChange = (providerKey: string) => {
    const preset = meta?.providers[providerKey];
    setForm((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        provider: providerKey,
        api_base_url: preset?.default_base_url || prev.api_base_url,
        model_name: preset?.default_model || prev.model_name,
      };
    });
  };

  const handleSave = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!form || saving) return;
    setSaving(true);
    try {
      const payload: Partial<AppSettings> = {};
      for (const key of SETTINGS_KEYS) {
        if (key === "api_key") {
          if (form.api_key.trim()) payload.api_key = form.api_key.trim();
          continue;
        }
        (payload as Record<string, unknown>)[key] = form[key];
      }
      const updated = await api.putSettings(payload);
      setSettings(updated);
      setForm({ ...updated, api_key: "" });
      toast.success("设置已保存");
      loadPotStatus().catch(() => {});
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存设置失败");
    } finally {
      setSaving(false);
    }
  };

  const handleClearApiKey = async () => {
    try {
      const updated = await api.putSettings({ clear_api_key: true });
      setSettings(updated);
      setForm((prev) =>
        prev
          ? { ...prev, api_key: "", api_key_configured: false, api_key_masked: "" }
          : prev
      );
      setAiTestResult(null);
      toast.success("已清除保存的 API Key");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "清除失败");
    }
  };

  const handleTestAi = async () => {
    if (!form || testingAi) return;
    setTestingAi(true);
    setAiTestResult(null);
    try {
      const res = await api.testAi({
        provider: form.provider,
        model_name: form.model_name,
        api_key: form.api_key.trim() || undefined,
        api_base_url: form.api_base_url,
        ai_proxy: form.ai_proxy,
      });
      setAiTestResult({
        ok: res.ok,
        text: res.ok ? res.message || "AI 接口连接正常" : res.error || "连接失败",
        latencyMs: res.latency_ms,
      });
    } catch (err) {
      setAiTestResult({
        ok: false,
        text: err instanceof Error ? err.message : "测试失败",
      });
    } finally {
      setTestingAi(false);
    }
  };

  const handleCheckRamdisk = async () => {
    if (!form || checkingRamdisk) return;
    setCheckingRamdisk(true);
    setRamdiskResult(null);
    try {
      const res = await api.checkRamdisk({ ramdisk_path: form.ramdisk_path });
      setRamdiskResult(res);
    } catch (err) {
      setRamdiskResult({
        ok: false,
        path: form.ramdisk_path,
        exists: false,
        writable: false,
        same_as_default: false,
        total_bytes: 0,
        free_bytes: 0,
        total_gb: 0,
        free_gb: 0,
        recommended_max_video_mb: 0,
        message: err instanceof Error ? err.message : "检测失败",
      });
    } finally {
      setCheckingRamdisk(false);
    }
  };

  const appendVar = (field: "rewrite_prompt" | "tid_prompt", token: string) => {
    const current = form[field];
    const sep = current && !current.endsWith(" ") && !current.endsWith("\n") ? " " : "";
    update(field, `${current}${sep}${token}`);
  };

  return (
    <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[248px_minmax(0,1fr)]">
      {/* Left Sticky Section Menu */}
      <aside className="lg:sticky lg:top-6 space-y-2">
        <div className="px-1 pb-1">
          <h2 className="text-base font-bold tracking-tight text-foreground">偏好与系统设置</h2>
          <p className="text-xs text-muted-foreground">按模块专注配置，修改统一即时保存</p>
        </div>

        <nav className="grid grid-cols-2 gap-1.5 sm:grid-cols-3 lg:grid-cols-1" aria-label="设置分组">
          {SECTIONS.map((item) => {
            const Icon = item.icon;
            const active = section === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setSection(item.id)}
                className={cn(
                  "flex items-center gap-3 rounded-2xl border px-3.5 py-2.5 text-left transition-all cursor-pointer",
                  active
                    ? "border-primary/45 bg-card text-foreground shadow-xs ring-2 ring-primary/12"
                    : "border-transparent bg-transparent text-muted-foreground hover:bg-card/70 hover:text-foreground"
                )}
              >
                <span
                  className={cn(
                    "flex h-8 w-8 shrink-0 items-center justify-center rounded-xl",
                    active ? "bg-primary/14 text-primary" : "bg-secondary text-muted-foreground"
                  )}
                >
                  <Icon className="h-4 w-4" />
                </span>
                <div className="min-w-0">
                  <div className={cn("text-xs font-semibold", active && "text-primary")}>
                    {item.label}
                  </div>
                  <div className="hidden truncate text-[11px] text-muted-foreground lg:block">
                    {item.desc}
                  </div>
                </div>
              </button>
            );
          })}
        </nav>
      </aside>

      {/* Right Focused Content Panel */}
      <div className="min-w-0 space-y-4">
        {/* Top Sticky Unsaved Changes Bar (never collides with bottom LogDrawer) */}
        {isDirty && (
          <div className="sticky top-4 z-20 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-primary/45 bg-card/95 px-4 py-2.5 shadow-lg backdrop-blur-md">
            <div className="flex items-center gap-2 text-xs font-medium text-foreground">
              <span className="h-2 w-2 rounded-full bg-primary animate-pulse" />
              <span>你有尚未保存的配置修改</span>
            </div>
            <div className="flex items-center gap-2">
              <Button
                size="xs"
                variant="ghost"
                disabled={saving}
                onClick={() => {
                  if (savedSettings) setForm({ ...savedSettings, api_key: "" });
                }}
              >
                <Undo2 className="h-3.5 w-3.5" />
                放弃修改
              </Button>
              <Button size="xs" disabled={saving} onClick={() => handleSave()}>
                <Save className="h-3.5 w-3.5" />
                {saving ? "保存中..." : "立即保存"}
              </Button>
            </div>
          </div>
        )}

        {section === "credentials" && <CredentialsCard />}

        <form onSubmit={handleSave} className="space-y-4">
          {section === "ai" && (
            <Card className="animate-editorial-in">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <Bot className="h-4 w-4 text-primary" />
                  <CardTitle>AI 改写与模型配置</CardTitle>
                </div>
                <Button
                  size="sm"
                  variant="softCyan"
                  disabled={testingAi}
                  onClick={handleTestAi}
                >
                  {testingAi ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Sparkles className="h-3.5 w-3.5" />
                  )}
                  {testingAi ? "测速中..." : "测试 AI 连通性"}
                </Button>
              </CardHeader>

              <CardContent className="space-y-4">
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  <Field label="AI 服务商">
                    <Select
                      value={form.provider}
                      onChange={(e) => handleProviderChange(e.target.value)}
                    >
                      {Object.entries(meta?.providers ?? {}).map(([k, v]) => (
                        <option key={k} value={k}>
                          {v.label}
                        </option>
                      ))}
                    </Select>
                  </Field>

                  <Field label="模型名称">
                    <Input
                      value={form.model_name}
                      onChange={(e) => update("model_name", e.target.value)}
                    />
                  </Field>

                  <Field label="API Base URL" className="md:col-span-2">
                    <Input
                      value={form.api_base_url}
                      onChange={(e) => update("api_base_url", e.target.value)}
                    />
                  </Field>

                  <Field label="API Key" className="md:col-span-2">
                    <div className="flex items-center gap-2">
                      <Input
                        type="password"
                        autoComplete="off"
                        value={form.api_key}
                        onChange={(e) => update("api_key", e.target.value)}
                        placeholder={
                          savedSettings?.api_key_configured
                            ? `已配置 (${savedSettings.api_key_masked})，留空保持不变`
                            : "请输入 API Key"
                        }
                      />
                      {savedSettings?.api_key_configured && (
                        <ConfirmButton
                          size="sm"
                          variant="outline"
                          confirmLabel="确认清空 Key?"
                          onConfirm={handleClearApiKey}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          清空
                        </ConfirmButton>
                      )}
                    </div>
                  </Field>

                  <Field label="默认兜底分区" hint="AI 推荐失败时回退">
                    <CategoryCombobox
                      categories={meta?.categories ?? []}
                      value={form.fallback_tid}
                      onChange={(tid) => update("fallback_tid", tid)}
                    />
                  </Field>

                  <Field label="AI 接口代理" hint="默认留空直连">
                    <Input
                      value={form.ai_proxy}
                      onChange={(e) => update("ai_proxy", e.target.value)}
                      placeholder="调用海外大模型时按需填写"
                    />
                  </Field>
                </div>

                {aiTestResult && (
                  <div
                    className={cn(
                      "flex items-center justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-xs",
                      aiTestResult.ok
                        ? "border-emerald-400/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                        : "border-red-400/40 bg-red-500/10 text-red-700 dark:text-red-300"
                    )}
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      {aiTestResult.ok ? (
                        <CheckCircle2 className="h-4 w-4 shrink-0" />
                      ) : (
                        <XCircle className="h-4 w-4 shrink-0" />
                      )}
                      <span className="break-all">{aiTestResult.text}</span>
                    </div>
                    {aiTestResult.latencyMs !== undefined && (
                      <span className="num-tabular shrink-0 rounded-md bg-card/70 px-2 py-0.5 font-mono text-[11px]">
                        {aiTestResult.latencyMs} ms
                      </span>
                    )}
                  </div>
                )}

                <div className="flex justify-end pt-1">
                  <Button type="submit" disabled={saving || !isDirty}>
                    <Save className="h-4 w-4" />
                    {saving ? "保存中..." : "保存配置"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          {section === "network" && (
            <Card className="animate-editorial-in">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <Globe className="h-4 w-4 text-cyan" />
                  <CardTitle>网络代理、画质与上传线路</CardTitle>
                </div>
              </CardHeader>

              <CardContent className="space-y-4">
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  <Field label="YouTube 代理" hint="留空直连">
                    <Input
                      value={form.proxy}
                      onChange={(e) => update("proxy", e.target.value)}
                      placeholder="如 http://127.0.0.1:7890"
                    />
                  </Field>

                  <Field label="B 站上传代理" hint="默认留空直连国内">
                    <Input
                      value={form.bilibili_proxy}
                      onChange={(e) => update("bilibili_proxy", e.target.value)}
                      placeholder="留空直连，避免走海外代理触发风控"
                    />
                  </Field>

                  <Field label="B 站上传线路">
                    <Select
                      value={form.bilibili_upload_line}
                      onChange={(e) => update("bilibili_upload_line", e.target.value)}
                    >
                      {UPLOAD_LINE_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </Select>
                  </Field>

                  <Field label="YouTube Cookies 策略">
                    <Select
                      value={form.youtube_cookie_mode}
                      onChange={(e) =>
                        update(
                          "youtube_cookie_mode",
                          e.target.value as AppSettings["youtube_cookie_mode"]
                        )
                      }
                    >
                      {YOUTUBE_COOKIE_MODES.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </Select>
                  </Field>

                  <Field label="YouTube 画质与编码偏好">
                    <Select
                      value={form.youtube_quality}
                      onChange={(e) =>
                        update(
                          "youtube_quality",
                          e.target.value as AppSettings["youtube_quality"]
                        )
                      }
                    >
                      {YOUTUBE_QUALITY_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </Select>
                  </Field>

                  <Field label="PO Token 服务地址">
                    <Input
                      value={form.pot_base_url}
                      onChange={(e) => update("pot_base_url", e.target.value)}
                      placeholder="http://127.0.0.1:4416"
                    />
                  </Field>
                </div>

                <div className="flex items-center justify-between gap-3 rounded-2xl border border-border/80 bg-background/60 px-4 py-3">
                  <div className="space-y-0.5">
                    <div className="text-sm font-semibold">启用 PO Token Provider</div>
                    <p className="text-xs text-muted-foreground">
                      自动托管本地 bgutil-pot 服务，显著减少 YouTube 人机验证并支持 4K 最高画质
                    </p>
                  </div>
                  <Switch
                    checked={form.pot_enabled}
                    onCheckedChange={(checked) => update("pot_enabled", checked)}
                  />
                </div>

                <div className="flex justify-end pt-1">
                  <Button type="submit" disabled={saving || !isDirty}>
                    <Save className="h-4 w-4" />
                    {saving ? "保存中..." : "保存配置"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          {section === "workflow" && (
            <Card className="animate-editorial-in">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <ShieldAlert className="h-4 w-4 text-primary" />
                  <CardTitle>审核节奏、防风控冷却与容错</CardTitle>
                </div>
              </CardHeader>

              <CardContent className="space-y-4">
                <div className="space-y-2.5">
                  <div className="flex items-center justify-between gap-3 rounded-2xl border border-border/80 bg-background/60 px-4 py-3">
                    <div className="space-y-0.5">
                      <div className="text-sm font-semibold">开启上传前人工审核</div>
                      <p className="text-xs text-muted-foreground">
                        关闭后，AI 改写完成将直接进入下载与投稿队列（全自动无人值守模式）
                      </p>
                    </div>
                    <Switch
                      checked={form.require_review}
                      onCheckedChange={(checked) => update("require_review", checked)}
                    />
                  </div>

                  <div className="flex items-center justify-between gap-3 rounded-2xl border border-border/80 bg-background/60 px-4 py-3">
                    <div className="space-y-0.5">
                      <div className="text-sm font-semibold">自动预下载下一条视频</div>
                      <p className="text-xs text-muted-foreground">
                        开启后在上传或冷却期间自动预下载最多 1 个已审核视频；关闭后可按需手动预下载
                      </p>
                    </div>
                    <Switch
                      checked={form.auto_predownload}
                      onCheckedChange={(checked) => update("auto_predownload", checked)}
                    />
                  </div>

                  <div className="flex items-center justify-between gap-3 rounded-2xl border border-border/80 bg-background/60 px-4 py-3">
                    <div className="space-y-0.5">
                      <div className="text-sm font-semibold">上传成功后自动清理本地视频和封面</div>
                      <p className="text-xs text-muted-foreground">
                        上传失败时仍会自动保留本地文件，便于免重下直接重试上传
                      </p>
                    </div>
                    <Switch
                      checked={form.auto_cleanup_files}
                      onCheckedChange={(checked) => update("auto_cleanup_files", checked)}
                    />
                  </div>

                  <div className="rounded-2xl border border-border/80 bg-background/60 px-4 py-3 space-y-3">
                    <div className="flex items-center justify-between gap-3">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-1.5 text-sm font-semibold">
                          <HardDrive className="h-3.5 w-3.5 text-cyan" />
                          <span>优先使用内存盘下载（超大视频自动回落硬盘）</span>
                        </div>
                        <p className="text-xs text-muted-foreground">
                          可选项，默认关闭。开启后优先将视频下载并合并到内存盘，大幅减少 SSD 写入；若内存盘未挂载、空间不足或视频超过上限则自动回落到本地硬盘
                        </p>
                      </div>
                      <Switch
                        checked={form.ramdisk_enabled}
                        onCheckedChange={(checked) => update("ramdisk_enabled", checked)}
                      />
                    </div>

                    {form.ramdisk_enabled && (
                      <div className="space-y-3 border-t border-border/70 pt-3">
                        <div className="grid grid-cols-1 gap-3 md:grid-cols-[minmax(0,1fr)_220px]">
                          <Field label="内存盘目录路径" hint="如 R:\ 或 R:\BiliSync">
                            <div className="flex items-center gap-2">
                              <Input
                                value={form.ramdisk_path}
                                onChange={(e) => {
                                  update("ramdisk_path", e.target.value);
                                  if (ramdiskResult) setRamdiskResult(null);
                                }}
                                placeholder="例如 R:\ 或 R:\BiliSync"
                              />
                              <Button
                                type="button"
                                size="sm"
                                variant="softCyan"
                                disabled={checkingRamdisk}
                                onClick={handleCheckRamdisk}
                                className="shrink-0"
                              >
                                {checkingRamdisk ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <HardDrive className="h-3.5 w-3.5" />
                                )}
                                {checkingRamdisk ? "检测中..." : "检测路径"}
                              </Button>
                            </div>
                          </Field>

                          <Field label="单视频体积上限（MB）" hint="超限自动回落硬盘">
                            <Input
                              type="number"
                              min={128}
                              max={65536}
                              step={128}
                              value={form.ramdisk_max_video_mb}
                              onChange={(e) =>
                                update("ramdisk_max_video_mb", Number(e.target.value))
                              }
                              className="num-tabular"
                            />
                          </Field>
                        </div>

                        {ramdiskResult && (
                          <div
                            className={cn(
                              "flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs",
                              ramdiskResult.ok
                                ? "border-emerald-400/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                                : "border-red-400/40 bg-red-500/10 text-red-700 dark:text-red-300"
                            )}
                          >
                            <div className="flex items-center gap-2 min-w-0">
                              {ramdiskResult.ok ? (
                                <CheckCircle2 className="h-4 w-4 shrink-0" />
                              ) : (
                                <XCircle className="h-4 w-4 shrink-0" />
                              )}
                              <span className="break-all">{ramdiskResult.message}</span>
                            </div>
                            {ramdiskResult.ok &&
                              ramdiskResult.recommended_max_video_mb >= 128 &&
                              ramdiskResult.recommended_max_video_mb !== form.ramdisk_max_video_mb && (
                                <Button
                                  type="button"
                                  size="xs"
                                  variant="outline"
                                  onClick={() =>
                                    update(
                                      "ramdisk_max_video_mb",
                                      ramdiskResult.recommended_max_video_mb
                                    )
                                  }
                                >
                                  采用建议上限 ({ramdiskResult.recommended_max_video_mb} MB)
                                </Button>
                              )}
                          </div>
                        )}

                        <p className="text-[11px] leading-relaxed text-muted-foreground">
                          提示：音视频合并峰值约占用 2 倍视频体积，建议上限设为内存盘容量的 40%～45%（例如 5 GB 动态内存盘建议设为 2048 MB）。开启后系统会自动避免在上传期间重叠预下载，防止撑爆内存；若下载中途空间不足也会自动清理并无缝回落到本地硬盘重试。
                        </p>
                      </div>
                    )}
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  <Field label="审核倒计时（秒）" hint="0 = 永久等待手动确认">
                    <Input
                      type="number"
                      min={0}
                      max={3600}
                      value={form.review_timeout_seconds}
                      onChange={(e) => update("review_timeout_seconds", Number(e.target.value))}
                      className="num-tabular"
                    />
                  </Field>

                  <Field label="上传冷却间隔（分钟）" hint="防 B 站频繁投稿风控">
                    <Input
                      type="number"
                      min={1}
                      max={120}
                      value={form.upload_interval_minutes}
                      onChange={(e) => update("upload_interval_minutes", Number(e.target.value))}
                      className="num-tabular"
                    />
                  </Field>
                </div>

                {/* Collapsible Advanced Resilience Controls */}
                <Collapsible.Root
                  open={advancedOpen}
                  onOpenChange={setAdvancedOpen}
                  className="rounded-2xl border border-border/80 bg-secondary/30"
                >
                  <Collapsible.Trigger asChild>
                    <button
                      type="button"
                      className="flex w-full items-center justify-between px-4 py-3 text-left text-xs font-semibold text-foreground/85 hover:text-primary transition-colors cursor-pointer"
                    >
                      <span>高级容错与批量参数（抖动 / 重试退避 / 超时 / 默认上限）</span>
                      <ChevronDown
                        className={cn(
                          "h-4 w-4 text-muted-foreground transition-transform duration-150",
                          advancedOpen && "rotate-180 text-primary"
                        )}
                      />
                    </button>
                  </Collapsible.Trigger>

                  <Collapsible.Content className="border-t border-border/70 p-4">
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                      <Field label="冷却随机抖动（0 ~ 1）">
                        <Input
                          type="number"
                          step={0.05}
                          min={0}
                          max={1}
                          value={form.jitter_ratio}
                          onChange={(e) => update("jitter_ratio", Number(e.target.value))}
                          className="num-tabular"
                        />
                      </Field>

                      <Field label="批量导入默认上限" hint="0 = 无上限">
                        <Input
                          type="number"
                          min={0}
                          value={form.default_batch_limit}
                          onChange={(e) => update("default_batch_limit", Number(e.target.value))}
                          className="num-tabular"
                        />
                      </Field>

                      <Field label="临时错误最大重试次数">
                        <Input
                          type="number"
                          min={0}
                          max={10}
                          value={form.max_retries}
                          onChange={(e) => update("max_retries", Number(e.target.value))}
                          className="num-tabular"
                        />
                      </Field>

                      <Field label="重试基础退避（秒）" hint="指数退避起点">
                        <Input
                          type="number"
                          min={2}
                          max={300}
                          value={form.base_retry_delay}
                          onChange={(e) => update("base_retry_delay", Number(e.target.value))}
                          className="num-tabular"
                        />
                      </Field>

                      <Field label="下载超时（秒）" hint="默认 2700 = 45 分钟">
                        <Input
                          type="number"
                          min={60}
                          max={14400}
                          value={form.download_timeout_seconds}
                          onChange={(e) =>
                            update("download_timeout_seconds", Number(e.target.value))
                          }
                          className="num-tabular"
                        />
                      </Field>
                    </div>
                  </Collapsible.Content>
                </Collapsible.Root>

                <div className="flex justify-end pt-1">
                  <Button type="submit" disabled={saving || !isDirty}>
                    <Save className="h-4 w-4" />
                    {saving ? "保存中..." : "保存配置"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          {section === "prompts" && (
            <Card className="animate-editorial-in">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <FileCode2 className="h-4 w-4 text-primary" />
                  <CardTitle>Prompt 工作室</CardTitle>
                </div>
                <div className="flex items-center gap-1.5">
                  {(meta?.default_rewrite_prompt || meta?.default_tid_prompt) && (
                    <Button
                      size="xs"
                      variant="softCyan"
                      onClick={() => {
                        if (meta.default_rewrite_prompt) {
                          update("rewrite_prompt", meta.default_rewrite_prompt);
                        }
                        if (meta.default_tid_prompt) {
                          update("tid_prompt", meta.default_tid_prompt);
                        }
                      }}
                    >
                      <RotateCcw className="h-3 w-3" />
                      载入默认模板
                    </Button>
                  )}
                  {(form.rewrite_prompt.trim() || form.tid_prompt.trim()) && (
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={() => {
                        update("rewrite_prompt", "");
                        update("tid_prompt", "");
                      }}
                    >
                      清空恢复内置
                    </Button>
                  )}
                </div>
              </CardHeader>

              <CardContent className="space-y-5">
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-foreground/90">自定义改写 Prompt</span>
                    <span className="num-tabular text-[11px] text-muted-foreground">
                      {form.rewrite_prompt.length} 字符 · 留空使用内置高效合并模板
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11px] text-muted-foreground">点击插入变量：</span>
                    {REWRITE_VARS.map((v) => (
                      <button
                        key={v}
                        type="button"
                        onClick={() => appendVar("rewrite_prompt", v)}
                        className="inline-flex items-center gap-0.5 rounded-lg border border-border/80 bg-secondary/70 px-2 py-0.5 font-mono text-[11px] text-foreground/85 transition-colors hover:border-primary/50 hover:bg-primary/10 hover:text-primary cursor-pointer"
                      >
                        <Plus className="h-2.5 w-2.5" />
                        {v}
                      </button>
                    ))}
                  </div>
                  <Textarea
                    rows={8}
                    value={form.rewrite_prompt}
                    onChange={(e) => update("rewrite_prompt", e.target.value)}
                    placeholder="留空即可，系统将自动使用经过调优的内置 Prompt..."
                    className="font-mono text-xs leading-relaxed"
                  />
                </div>

                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-foreground/90">自定义分区推荐 Prompt</span>
                    <span className="num-tabular text-[11px] text-muted-foreground">
                      {form.tid_prompt.length} 字符
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11px] text-muted-foreground">点击插入变量：</span>
                    {TID_VARS.map((v) => (
                      <button
                        key={v}
                        type="button"
                        onClick={() => appendVar("tid_prompt", v)}
                        className="inline-flex items-center gap-0.5 rounded-lg border border-border/80 bg-secondary/70 px-2 py-0.5 font-mono text-[11px] text-foreground/85 transition-colors hover:border-cyan/50 hover:bg-cyan/10 hover:text-[#0086B8] dark:hover:text-[#6CD3FA] cursor-pointer"
                      >
                        <Plus className="h-2.5 w-2.5" />
                        {v}
                      </button>
                    ))}
                  </div>
                  <Textarea
                    rows={7}
                    value={form.tid_prompt}
                    onChange={(e) => update("tid_prompt", e.target.value)}
                    placeholder="留空使用内置 B 站分区智能推荐 Prompt..."
                    className="font-mono text-xs leading-relaxed"
                  />
                </div>

                <div className="flex justify-end pt-1">
                  <Button type="submit" disabled={saving || !isDirty}>
                    <Save className="h-4 w-4" />
                    {saving ? "保存中..." : "保存配置"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}
        </form>
      </div>
    </div>
  );
}
