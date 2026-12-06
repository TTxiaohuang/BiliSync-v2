import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-xl text-sm font-medium transition-all duration-150 cursor-pointer active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60 disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default:
          "bg-gradient-to-r from-[#FB7299] to-[#F45A8D] text-white shadow-[0_6px_16px_-6px_rgba(251,114,153,0.65)] hover:brightness-105 dark:from-[#FF7CA3] dark:to-[#F66292] dark:text-[#230612]",
        cyan:
          "bg-[#00AEEC] text-white shadow-[0_6px_16px_-6px_rgba(0,174,236,0.55)] hover:bg-[#009DD6] dark:bg-[#23ADE5] dark:text-[#041822]",
        softPink:
          "bg-primary/12 text-primary hover:bg-primary/20 dark:bg-primary/16 dark:hover:bg-primary/24",
        softCyan:
          "bg-cyan/12 text-[#0086B8] hover:bg-cyan/20 dark:bg-cyan/16 dark:text-[#6CD3FA] dark:hover:bg-cyan/24",
        destructive:
          "bg-red-500/12 text-red-600 hover:bg-red-500/20 dark:bg-red-500/18 dark:text-red-400 dark:hover:bg-red-500/28",
        destructiveSolid:
          "bg-destructive text-destructive-foreground shadow-xs hover:bg-destructive/90",
        outline:
          "border border-border bg-card text-foreground hover:border-primary/40 hover:bg-secondary/60",
        secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/80",
        ghost: "text-muted-foreground hover:bg-secondary/80 hover:text-foreground",
        link: "text-cyan underline-offset-4 hover:underline",
      },
      size: {
        default: "h-9 px-4 py-2",
        sm: "h-8 rounded-xl px-3 text-xs",
        xs: "h-7 rounded-lg px-2.5 text-xs [&_svg]:size-3.5",
        icon: "h-8 w-8 rounded-xl",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, type = "button", ...props }, ref) => (
    <button
      ref={ref}
      type={type}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  )
);
Button.displayName = "Button";
