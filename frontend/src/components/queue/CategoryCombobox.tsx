import { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, Search, Sparkles, X } from "lucide-react";
import { cn } from "@/lib/utils";
import type { BilibiliCategoryGroup } from "@/types/api";

interface CategoryComboboxProps {
  categories: BilibiliCategoryGroup[];
  value: number;
  aiRecommendedTid?: number;
  disabled?: boolean;
  onInteract?: () => void;
  onChange: (tid: number) => void;
}

export function findCategoryDisplay(
  categories: BilibiliCategoryGroup[],
  tid: number
): { groupLabel: string; leafName: string } | null {
  for (const g of categories) {
    for (const c of g.children) {
      if (c.tid === tid) return { groupLabel: g.label, leafName: c.name };
    }
  }
  return null;
}

export function CategoryCombobox({
  categories,
  value,
  aiRecommendedTid,
  disabled,
  onInteract,
  onChange,
}: CategoryComboboxProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const selected = useMemo(() => findCategoryDisplay(categories, value), [categories, value]);

  const filteredGroups = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return categories;
    return categories
      .map((g) => {
        const groupLabel = g.label.toLowerCase();
        const groupMatches = groupLabel.includes(q) || `${groupLabel}区`.includes(q);
        const children = groupMatches
          ? g.children
          : g.children.filter(
              (c) => c.name.toLowerCase().includes(q) || String(c.tid).includes(q)
            );
        return { ...g, children };
      })
      .filter((g) => g.children.length > 0);
  }, [categories, query]);

  useEffect(() => {
    if (!open) return;
    window.setTimeout(() => searchRef.current?.focus(), 10);

    const onMouseDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        disabled={disabled}
        onClick={() => {
          onInteract?.();
          setOpen((v) => !v);
        }}
        className={cn(
          "flex h-9 w-full items-center justify-between gap-2 rounded-xl border border-input bg-background/80 px-3.5 text-sm text-foreground transition-all hover:border-primary/50 focus-visible:outline-none focus-visible:border-primary/70 focus-visible:ring-3 focus-visible:ring-primary/15 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer",
          open && "border-primary/70 bg-card ring-3 ring-primary/15"
        )}
      >
        <span className="flex min-w-0 items-center gap-1.5 truncate">
          {selected ? (
            <>
              <span className="text-xs text-muted-foreground">{selected.groupLabel}</span>
              <span className="text-muted-foreground/50">/</span>
              <span className="font-medium text-foreground">{selected.leafName}</span>
              <span className="num-tabular text-xs text-muted-foreground">({value})</span>
            </>
          ) : (
            <span className="num-tabular">分区 #{value}</span>
          )}
        </span>
        <ChevronDown
          className={cn(
            "h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-150",
            open && "rotate-180 text-primary"
          )}
        />
      </button>

      {open && (
        <div className="absolute left-0 right-0 top-[calc(100%+6px)] z-50 overflow-hidden rounded-2xl border border-border bg-popover shadow-2xl">
          <div className="relative border-b border-border/80 p-2">
            <Search className="pointer-events-none absolute left-4.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              ref={searchRef}
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索分区名或 TID（如 科技、数码、游戏、知识）..."
              className="h-8 w-full rounded-lg bg-secondary/70 pl-8 pr-7 text-xs text-foreground placeholder:text-muted-foreground focus:outline-none"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery("")}
                className="absolute right-4 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer"
                aria-label="清空搜索"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          <div className="max-h-64 overflow-y-auto p-1.5">
            {categories.length === 0 ? (
              <div className="py-6 text-center text-xs text-muted-foreground">
                正在加载 B 站分区列表，请稍候或刷新页面...
              </div>
            ) : filteredGroups.length === 0 ? (
              <div className="py-6 text-center text-xs text-muted-foreground">
                未找到匹配的 B 站分区
              </div>
            ) : (
              filteredGroups.map((group) => (
                <div key={group.label} className="mb-1.5 last:mb-0">
                  <div className="px-2.5 py-1 text-[11px] font-semibold text-muted-foreground/85">
                    {group.label}
                  </div>
                  <div className="grid grid-cols-1 gap-0.5 sm:grid-cols-2">
                    {group.children.map((leaf) => {
                      const isActive = leaf.tid === value;
                      const isAi = aiRecommendedTid !== undefined && leaf.tid === aiRecommendedTid;
                      return (
                        <button
                          key={leaf.tid}
                          type="button"
                          onClick={() => {
                            onInteract?.();
                            onChange(leaf.tid);
                            setOpen(false);
                            setQuery("");
                          }}
                          className={cn(
                            "flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors cursor-pointer",
                            isActive
                              ? "bg-primary/14 font-semibold text-primary"
                              : "text-foreground/90 hover:bg-secondary"
                          )}
                        >
                          <span className="flex min-w-0 items-center gap-1.5 truncate">
                            <span className="truncate">{leaf.name}</span>
                            {isAi && (
                              <span className="inline-flex items-center gap-0.5 rounded bg-cyan/15 px-1 py-0 text-[10px] font-semibold text-[#0086B8] dark:text-[#6CD3FA]">
                                <Sparkles className="h-2.5 w-2.5" />
                                AI
                              </span>
                            )}
                          </span>
                          <span className="flex shrink-0 items-center gap-1">
                            <span className="num-tabular text-[10px] text-muted-foreground">
                              {leaf.tid}
                            </span>
                            {isActive && <Check className="h-3.5 w-3.5 text-primary" />}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
