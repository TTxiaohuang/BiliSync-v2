import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold tracking-tight transition-colors whitespace-nowrap",
  {
    variants: {
      variant: {
        default: "bg-primary/14 text-primary dark:bg-primary/18",
        pink: "bg-[#FB7299]/14 text-[#D94873] dark:bg-[#FF7CA3]/18 dark:text-[#FF9EB9]",
        cyan: "bg-[#00AEEC]/14 text-[#0086B8] dark:bg-[#23ADE5]/18 dark:text-[#6CD3FA]",
        ok: "bg-emerald-500/14 text-emerald-700 dark:bg-emerald-500/18 dark:text-emerald-300",
        warn: "bg-amber-500/15 text-amber-700 dark:bg-amber-500/18 dark:text-amber-300",
        danger: "bg-red-500/14 text-red-700 dark:bg-red-500/18 dark:text-red-300",
        info: "bg-[#00AEEC]/14 text-[#0086B8] dark:bg-[#23ADE5]/18 dark:text-[#6CD3FA]",
        muted: "bg-secondary text-muted-foreground",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
);

const DOT_COLORS: Record<NonNullable<BadgeProps["variant"]>, string> = {
  default: "bg-primary",
  pink: "bg-[#FB7299]",
  cyan: "bg-[#00AEEC]",
  ok: "bg-emerald-500",
  warn: "bg-amber-500",
  danger: "bg-red-500",
  info: "bg-[#00AEEC]",
  muted: "bg-muted-foreground",
};

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {
  dot?: boolean;
  pulse?: boolean;
}

export function Badge({ className, variant = "default", dot, pulse, children, ...props }: BadgeProps) {
  const dotColor = DOT_COLORS[variant ?? "default"];
  return (
    <span className={cn(badgeVariants({ variant }), className)} {...props}>
      {dot && (
        <span className="relative flex h-1.5 w-1.5 shrink-0">
          {pulse && (
            <span
              className={cn(
                "absolute inline-flex h-full w-full animate-ping rounded-full opacity-75",
                dotColor
              )}
            />
          )}
          <span className={cn("relative inline-flex h-1.5 w-1.5 rounded-full", dotColor)} />
        </span>
      )}
      {children}
    </span>
  );
}
