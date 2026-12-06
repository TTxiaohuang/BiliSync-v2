import { useEffect, useState } from "react";
import { Button, type ButtonProps } from "@/components/ui/button";

interface ConfirmButtonProps extends Omit<ButtonProps, "onClick"> {
  confirmLabel?: string;
  onConfirm: () => void | Promise<void>;
  timeoutMs?: number;
}

/** Inline two-step confirmation button replacing jarring window.confirm popups. */
export function ConfirmButton({
  children,
  confirmLabel = "再次点击确认",
  onConfirm,
  timeoutMs = 3000,
  variant = "destructive",
  size = "sm",
  disabled,
  ...props
}: ConfirmButtonProps) {
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(false), timeoutMs);
    return () => window.clearTimeout(timer);
  }, [armed, timeoutMs]);

  const handleClick = async () => {
    if (!armed) {
      setArmed(true);
      return;
    }
    setArmed(false);
    setBusy(true);
    try {
      await onConfirm();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Button
      {...props}
      size={size}
      variant={armed ? "destructiveSolid" : variant}
      disabled={disabled || busy}
      onClick={handleClick}
    >
      {armed ? confirmLabel : children}
    </Button>
  );
}
