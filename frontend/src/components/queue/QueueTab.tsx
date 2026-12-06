import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ReviewWorkbench } from "@/components/queue/ReviewWorkbench";
import { TaskDetailPane } from "@/components/queue/TaskDetailPane";
import { TaskStreamSidebar } from "@/components/queue/TaskStreamSidebar";
import { WorkbenchTopBar, type QueueFilter } from "@/components/queue/WorkbenchTopBar";
import { useAppStore } from "@/store/useAppStore";
import type { TaskItem } from "@/types/api";

const PIPELINE_STATUSES = new Set([
  "uploading",
  "ready_to_upload",
  "downloading",
  "extracting",
  "rewriting",
]);

export function QueueTab() {
  const queue = useAppStore((s) => s.queue);
  const activeReviewId = useAppStore((s) => s.activeReviewId);
  const setActiveReviewId = useAppStore((s) => s.setActiveReviewId);

  const [filter, setFilter] = useState<QueueFilter>("all");
  const [selectedTaskId, setSelectedTaskId] = useState<number | null>(null);
  const prevReviewCountRef = useRef(0);
  const wasReviewingIdRef = useRef<number | null>(null);

  const reviewTasks = useMemo(
    () => queue.filter((t) => t.status === "awaiting_review"),
    [queue]
  );
  const pipelineTasks = useMemo(
    () => queue.filter((t) => PIPELINE_STATUSES.has(t.status)),
    [queue]
  );
  const waitingTasks = useMemo(
    () =>
      queue.filter(
        (t) => t.status === "ready_to_download" || t.status === "pending"
      ),
    [queue]
  );

  // Keep selectedTaskId valid and smoothly advance through reviews
  useEffect(() => {
    const prevReviewCount = prevReviewCountRef.current;
    prevReviewCountRef.current = reviewTasks.length;

    const currentTask =
      selectedTaskId !== null ? queue.find((t) => t.id === selectedTaskId) : undefined;

    if (!currentTask) {
      const nextId =
        (activeReviewId && reviewTasks.some((t) => t.id === activeReviewId)
          ? activeReviewId
          : reviewTasks[0]?.id) ??
        pipelineTasks[0]?.id ??
        waitingTasks[0]?.id ??
        null;
      setSelectedTaskId(nextId);
      wasReviewingIdRef.current =
        nextId !== null && reviewTasks.some((t) => t.id === nextId) ? nextId : null;
      return;
    }

    if (currentTask.status === "awaiting_review") {
      wasReviewingIdRef.current = currentTask.id;
      return;
    }

    // If the task the user was actively reviewing just left awaiting_review (approved/auto-passed),
    // automatically advance to the next awaiting_review task if one is waiting.
    if (wasReviewingIdRef.current === currentTask.id) {
      if (reviewTasks.length > 0) {
        const nextReviewId = reviewTasks[0].id;
        setSelectedTaskId(nextReviewId);
        setActiveReviewId(nextReviewId);
        wasReviewingIdRef.current = nextReviewId;
        return;
      }
      wasReviewingIdRef.current = null;
      return;
    }

    // When transitioning from 0 reviews to >0 reviews while viewing a passive pending item
    if (prevReviewCount === 0 && reviewTasks.length > 0 && currentTask.status === "pending") {
      const nextReviewId = reviewTasks[0].id;
      setSelectedTaskId(nextReviewId);
      setActiveReviewId(nextReviewId);
      wasReviewingIdRef.current = nextReviewId;
    }
  }, [queue, reviewTasks, pipelineTasks, waitingTasks, selectedTaskId, activeReviewId, setActiveReviewId]);

  const handleSelectTask = useCallback(
    (task: TaskItem) => {
      setSelectedTaskId(task.id);
      if (task.status === "awaiting_review") {
        setActiveReviewId(task.id);
        wasReviewingIdRef.current = task.id;
      } else {
        wasReviewingIdRef.current = null;
      }
    },
    [setActiveReviewId]
  );

  const handleSelectReviewTask = useCallback(
    (taskId: number) => {
      setSelectedTaskId(taskId);
      setActiveReviewId(taskId);
      wasReviewingIdRef.current = taskId;
    },
    [setActiveReviewId]
  );

  const handleJumpToReview = useCallback(() => {
    const target =
      reviewTasks.find((t) => t.id === activeReviewId) ?? reviewTasks[0];
    if (target) {
      setSelectedTaskId(target.id);
      setActiveReviewId(target.id);
      wasReviewingIdRef.current = target.id;
      if (filter !== "all" && filter !== "review") {
        setFilter("all");
      }
    }
  }, [reviewTasks, activeReviewId, setActiveReviewId, filter]);

  const selectedTask = useMemo(() => {
    if (selectedTaskId !== null) {
      const found = queue.find((t) => t.id === selectedTaskId);
      if (found) return found;
    }
    return reviewTasks[0] ?? pipelineTasks[0] ?? waitingTasks[0] ?? null;
  }, [queue, selectedTaskId, reviewTasks, pipelineTasks, waitingTasks]);

  const isReviewingSelected = selectedTask?.status === "awaiting_review";

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/* Unified Single-Row Top Command Bar */}
      <WorkbenchTopBar
        activeFilter={filter}
        onSelectFilter={setFilter}
        onJumpToReview={handleJumpToReview}
      />

      {/* Master-Detail Split Workspace (Locked Height on Desktop, Independent Scrolls) */}
      <div className="flex min-h-0 flex-1 flex-col gap-3 lg:flex-row lg:overflow-hidden">
        <TaskStreamSidebar
          reviewTasks={reviewTasks}
          pipelineTasks={pipelineTasks}
          waitingTasks={waitingTasks}
          filter={filter}
          onFilterChange={setFilter}
          selectedTaskId={selectedTask?.id ?? null}
          onSelectTask={handleSelectTask}
        />

        <section className="min-h-0 min-w-0 flex-1">
          {isReviewingSelected && selectedTask ? (
            <ReviewWorkbench
              reviewTasks={reviewTasks}
              selectedTask={selectedTask}
              onSelectReviewTask={handleSelectReviewTask}
            />
          ) : (
            <TaskDetailPane
              task={selectedTask}
              reviewCount={reviewTasks.length}
              onJumpToReview={handleJumpToReview}
            />
          )}
        </section>
      </div>
    </div>
  );
}
