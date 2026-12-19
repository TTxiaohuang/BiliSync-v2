import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function safeHref(url?: string | null): string {
  const raw = (url ?? "").trim();
  if (/^https?:\/\//i.test(raw)) return raw;
  return "#";
}

export function sliceByCodePoints(text: string, maxLen: number): string {
  return Array.from(text).slice(0, maxLen).join("");
}

const TAG_CLEAN_RE = /[^\u4e00-\u9fffA-Za-z0-9]+/g;
const TAG_SPLIT_RE = /[\s,，、#|/]+/;

/** Mirrors backend filter_valid_tags rules so users see exact Bilibili-valid tags live. */
export function sanitizeSingleTag(raw: string): string {
  return raw.trim().replace(TAG_CLEAN_RE, "").slice(0, 20);
}

export function splitAndSanitizeTags(input: string, existing: string[] = []): string[] {
  const parts = input.split(TAG_SPLIT_RE).filter(Boolean);
  const result = [...existing];
  const seen = new Set(existing.map((t) => t.toLowerCase()));
  for (const part of parts) {
    const cleaned = sanitizeSingleTag(part);
    if (!cleaned || seen.has(cleaned.toLowerCase())) continue;
    if (result.length >= 10) break;
    result.push(cleaned);
    seen.add(cleaned.toLowerCase());
  }
  return result;
}

export function proxyThumbnailUrl(
  url?: string | null,
  size: "thumb" | "full" = "thumb"
): string | null {
  const raw = (url ?? "").trim();
  if (!/^https?:\/\//i.test(raw)) return null;
  try {
    const host = new URL(raw).hostname.toLowerCase();
    if (["i.ytimg.com", "i9.ytimg.com", "img.youtube.com", "yt3.ggpht.com"].includes(host)) {
      const sizeParam = size === "full" ? "&size=full" : "";
      return `/api/proxy-image?url=${encodeURIComponent(raw)}${sizeParam}`;
    }
  } catch {
    return null;
  }
  return raw;
}
