import { useEffect, useRef } from "react";
import type { ActiveTab } from "@/types/api";

const BASE_DOC_TITLE = "BiliSync v2";

export function useReviewAttention(
  headReviewId: number | null,
  headReviewTitle: string,
  activeTab: ActiveTab,
  onFocusQueue: () => void
) {
  const notifiedIdRef = useRef<number | null>(null);
  const titleRef = useRef(headReviewTitle);
  titleRef.current = headReviewTitle;

  useEffect(() => {
    if (headReviewId === null) {
      notifiedIdRef.current = null;
      document.title = BASE_DOC_TITLE;
      return;
    }

    let alt = true;
    document.title = `【待审核】${BASE_DOC_TITLE}`;
    const timer = window.setInterval(() => {
      alt = !alt;
      document.title = alt ? `【待审核】${BASE_DOC_TITLE}` : BASE_DOC_TITLE;
    }, 1200);

    return () => {
      window.clearInterval(timer);
      document.title = BASE_DOC_TITLE;
    };
  }, [headReviewId]);

  useEffect(() => {
    if (headReviewId === null || notifiedIdRef.current === headReviewId) return;
    notifiedIdRef.current = headReviewId;
    if (
      typeof Notification !== "undefined" &&
      Notification.permission === "granted" &&
      (document.hidden || activeTab !== "queue")
    ) {
      try {
        const n = new Notification("BiliSync 待人工审核", {
          body: titleRef.current || `任务 #${headReviewId}`,
          tag: `bilisync-review-${headReviewId}`,
        });
        n.onclick = () => {
          window.focus();
          onFocusQueue();
          n.close();
        };
      } catch {
        // ignore notification failure
      }
    }
  }, [headReviewId, activeTab, onFocusQueue]);
}
