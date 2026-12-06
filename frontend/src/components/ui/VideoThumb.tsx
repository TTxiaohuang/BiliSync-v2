import { memo, useEffect, useState } from "react";
import { Film } from "lucide-react";
import { cn, proxyThumbnailUrl } from "@/lib/utils";

interface VideoThumbProps {
  url?: string | null;
  alt?: string;
  size?: "thumb" | "full";
  className?: string;
  iconClassName?: string;
  children?: React.ReactNode;
}

export const VideoThumb = memo(function VideoThumb({
  url,
  alt = "视频封面",
  size = "thumb",
  className,
  iconClassName,
  children,
}: VideoThumbProps) {
  const src = proxyThumbnailUrl(url, size);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  return (
    <div
      className={cn(
        "relative aspect-video overflow-hidden rounded-xl border border-border/70 bg-gradient-to-br from-[#FB7299]/10 via-secondary to-[#00AEEC]/12 shrink-0",
        className
      )}
    >
      {src && !failed ? (
        <img
          src={src}
          alt={alt}
          loading="lazy"
          decoding="async"
          className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
          onError={() => setFailed(true)}
        />
      ) : (
        <div className="flex h-full w-full flex-col items-center justify-center gap-1 text-muted-foreground/65">
          <Film className={cn("h-5 w-5", iconClassName)} />
        </div>
      )}
      {children}
    </div>
  );
});
