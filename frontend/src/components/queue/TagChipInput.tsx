import { forwardRef, useImperativeHandle, useMemo, useRef, useState } from "react";
import { Plus, X } from "lucide-react";
import { cn, sanitizeSingleTag, splitAndSanitizeTags } from "@/lib/utils";

export interface TagChipInputHandle {
  flushDraft: () => string[];
}

interface TagChipInputProps {
  tags: string[];
  suggestions?: string[];
  onChange: (next: string[]) => void;
  onInteract?: () => void;
  disabled?: boolean;
}

export const TagChipInput = forwardRef<TagChipInputHandle, TagChipInputProps>(function TagChipInput(
  { tags, suggestions = [], onChange, onInteract, disabled },
  ref
) {
  const [draft, setDraft] = useState("");
  const isComposingRef = useRef(false);

  const commitDraft = (raw: string): string[] => {
    const trimmed = raw.trim();
    if (!trimmed) {
      setDraft("");
      return tags;
    }
    const next = splitAndSanitizeTags(trimmed, tags);
    setDraft("");
    if (next.length !== tags.length) {
      onInteract?.();
      onChange(next);
    }
    return next;
  };

  useImperativeHandle(
    ref,
    () => ({
      flushDraft: () => commitDraft(draft),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [draft, tags, onChange, onInteract]
  );

  const removeAt = (idx: number) => {
    onInteract?.();
    onChange(tags.filter((_, i) => i !== idx));
  };

  const addSuggestion = (raw: string) => {
    if (disabled || tags.length >= 10) return;
    const next = splitAndSanitizeTags(raw, tags);
    if (next.length !== tags.length) {
      onInteract?.();
      onChange(next);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (isComposingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) {
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      return;
    }
    if (e.key === "Enter" || e.key === "," || e.key === "，" || e.key === " ") {
      if (draft.trim()) {
        e.preventDefault();
        commitDraft(draft);
      } else if (e.key !== "Enter") {
        e.preventDefault();
      }
    } else if (e.key === "Backspace" && !draft && tags.length > 0) {
      e.preventDefault();
      removeAt(tags.length - 1);
    }
  };

  const cleanedPreview = draft.trim() ? sanitizeSingleTag(draft) : "";
  const previewDiffers = Boolean(draft.trim()) && cleanedPreview !== draft.trim();

  const availableSuggestions = useMemo(() => {
    if (!suggestions.length || tags.length >= 10) return [];
    const existing = new Set(tags.map((t) => t.toLowerCase()));
    const out: string[] = [];
    const seen = new Set<string>();
    for (const raw of suggestions) {
      const cleaned = sanitizeSingleTag(raw);
      const lower = cleaned.toLowerCase();
      if (!cleaned || existing.has(lower) || seen.has(lower)) continue;
      seen.add(lower);
      out.push(cleaned);
      if (out.length >= 8) break;
    }
    return out;
  }, [suggestions, tags]);

  return (
    <div className="space-y-1.5">
      <div
        className={cn(
          "flex min-h-10 flex-wrap items-center gap-1.5 rounded-xl border border-input bg-background/80 px-2.5 py-1.5 transition-all focus-within:border-primary/70 focus-within:bg-card focus-within:ring-3 focus-within:ring-primary/15",
          disabled && "opacity-60"
        )}
      >
        {tags.map((tag, idx) => (
          <span
            key={`${tag}-${idx}`}
            className="inline-flex items-center gap-1 rounded-lg bg-primary/12 px-2 py-0.5 text-xs font-medium text-primary"
          >
            <span>{tag}</span>
            {!disabled && (
              <button
                type="button"
                onClick={() => removeAt(idx)}
                className="rounded p-0.5 transition-colors hover:bg-primary/20 cursor-pointer"
                aria-label={`移除标签 ${tag}`}
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </span>
        ))}
        <input
          type="text"
          value={draft}
          disabled={disabled || tags.length >= 10}
          onFocus={() => onInteract?.()}
          onCompositionStart={() => {
            isComposingRef.current = true;
          }}
          onCompositionEnd={() => {
            isComposingRef.current = false;
          }}
          onChange={(e) => {
            onInteract?.();
            setDraft(e.target.value);
          }}
          onKeyDown={handleKeyDown}
          onBlur={() => commitDraft(draft)}
          onPaste={(e) => {
            const text = e.clipboardData.getData("text");
            if (/[\s,，、#|/]/.test(text)) {
              e.preventDefault();
              commitDraft(text);
            }
          }}
          placeholder={
            tags.length >= 10
              ? "已达 10 个标签上限"
              : tags.length === 0
              ? "输入标签后按回车或空格..."
              : "继续添加标签..."
          }
          className="min-w-[110px] flex-1 bg-transparent py-0.5 text-sm outline-none placeholder:text-muted-foreground/65"
        />
      </div>

      {previewDiffers && (
        <p className="text-[11px] text-amber-600 dark:text-amber-400">
          B 站标签仅支持中英文和数字（≤20字），将自动清洗为：
          <strong>{cleanedPreview || "（空）"}</strong>
        </p>
      )}

      {availableSuggestions.length > 0 && !disabled && (
        <div className="flex flex-wrap items-center gap-1 pt-0.5">
          <span className="text-[11px] text-muted-foreground">原视频候选：</span>
          {availableSuggestions.map((tag) => (
            <button
              key={tag}
              type="button"
              onClick={() => addSuggestion(tag)}
              className="inline-flex items-center gap-0.5 rounded-full border border-border/80 bg-card px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-cyan/60 hover:bg-cyan/10 hover:text-[#0086B8] dark:hover:text-[#6CD3FA] cursor-pointer"
            >
              <Plus className="h-2.5 w-2.5" />
              {tag}
            </button>
          ))}
        </div>
      )}
    </div>
  );
});
