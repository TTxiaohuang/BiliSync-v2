import type { LogEntry, WorkerSnapshot } from "@/types/api";

export interface SharedSSECallbacks {
  onOpen: () => void;
  onError: () => void;
  onState: (worker: WorkerSnapshot) => void;
  onRefresh: () => void;
  onLog: (entry: LogEntry) => void;
}

type BusMessage =
  | { type: "PING"; from: string }
  | { type: "PONG"; from: string; connected: boolean; lastState: WorkerSnapshot | null }
  | { type: "HEARTBEAT"; from: string; connected: boolean }
  | { type: "LEADER_BYE"; from: string }
  | { type: "SSE_OPEN"; from: string }
  | { type: "SSE_ERROR"; from: string }
  | { type: "SSE_STATE"; from: string; payload: WorkerSnapshot }
  | { type: "SSE_REFRESH"; from: string }
  | { type: "SSE_LOG"; from: string; payload: LogEntry };

const CHANNEL_NAME = "bilisync-sse-shared-v2";
const ELECT_WAIT_MS = 220;
const HEARTBEAT_MS = 2000;
const LEADER_TIMEOUT_MS = 5000;

/**
 * Shares a single EventSource('/api/events') connection across all open browser tabs
 * using BroadcastChannel leader election so HTTP/1.1's 6-connection limit is never exhausted.
 */
export function createSharedSSE(callbacks: SharedSSECallbacks): () => void {
  let disposed = false;
  let es: EventSource | null = null;
  let isLeader = false;
  let connected = false;
  let lastState: WorkerSnapshot | null = null;
  let leaderId: string | null = null;
  let lastLeaderSeen = 0;

  let electTimer: number | null = null;
  let heartbeatTimer: number | null = null;
  let watchdogTimer: number | null = null;

  const tabId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;

  const openDirectSSE = (broadcast?: (msg: BusMessage) => void) => {
    if (disposed || es) return;
    const source = new EventSource("/api/events");
    es = source;

    source.onopen = () => {
      connected = true;
      callbacks.onOpen();
      broadcast?.({ type: "SSE_OPEN", from: tabId });
    };

    source.onerror = () => {
      connected = false;
      callbacks.onError();
      broadcast?.({ type: "SSE_ERROR", from: tabId });
    };

    source.addEventListener("state", (ev) => {
      try {
        const worker = JSON.parse((ev as MessageEvent).data) as WorkerSnapshot;
        lastState = worker;
        callbacks.onState(worker);
        broadcast?.({ type: "SSE_STATE", from: tabId, payload: worker });
      } catch {
        // ignore malformed chunk
      }
    });

    source.addEventListener("refresh", () => {
      callbacks.onRefresh();
      broadcast?.({ type: "SSE_REFRESH", from: tabId });
    });

    source.addEventListener("log", (ev) => {
      try {
        const entry = JSON.parse((ev as MessageEvent).data) as LogEntry;
        callbacks.onLog(entry);
        broadcast?.({ type: "SSE_LOG", from: tabId, payload: entry });
      } catch {
        // ignore malformed chunk
      }
    });
  };

  const closeSSE = () => {
    if (es) {
      es.close();
      es = null;
    }
    connected = false;
  };

  if (typeof BroadcastChannel === "undefined") {
    openDirectSSE();
    return () => {
      disposed = true;
      closeSSE();
    };
  }

  const bc = new BroadcastChannel(CHANNEL_NAME);
  const post = (msg: BusMessage) => {
    if (disposed) return;
    try {
      bc.postMessage(msg);
    } catch {
      // ignore closed channel errors
    }
  };

  const clearTimers = () => {
    if (electTimer !== null) {
      window.clearTimeout(electTimer);
      electTimer = null;
    }
    if (heartbeatTimer !== null) {
      window.clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
    if (watchdogTimer !== null) {
      window.clearInterval(watchdogTimer);
      watchdogTimer = null;
    }
  };

  const becomeLeader = () => {
    if (disposed || isLeader) return;
    clearTimers();
    isLeader = true;
    leaderId = tabId;
    openDirectSSE(post);
    post({ type: "HEARTBEAT", from: tabId, connected });
    heartbeatTimer = window.setInterval(() => {
      post({ type: "HEARTBEAT", from: tabId, connected });
    }, HEARTBEAT_MS);
  };

  const startWatchdog = () => {
    if (watchdogTimer !== null) return;
    watchdogTimer = window.setInterval(() => {
      if (disposed || isLeader) return;
      if (Date.now() - lastLeaderSeen > LEADER_TIMEOUT_MS) {
        leaderId = null;
        scheduleElection(50 + Math.floor(Math.random() * 150));
      }
    }, 1500);
  };

  const becomeFollower = (newLeaderId: string, leaderConnected: boolean, stateSnapshot?: WorkerSnapshot | null) => {
    if (disposed) return;
    if (isLeader) {
      isLeader = false;
      closeSSE();
    }
    if (heartbeatTimer !== null) {
      window.clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
    if (electTimer !== null) {
      window.clearTimeout(electTimer);
      electTimer = null;
    }
    const wasConnected = connected;
    connected = leaderConnected;
    leaderId = newLeaderId;
    lastLeaderSeen = Date.now();
    startWatchdog();
    if (leaderConnected && !wasConnected) {
      callbacks.onOpen();
    }
    if (stateSnapshot) {
      callbacks.onState(stateSnapshot);
    }
  };

  const scheduleElection = (delayMs = ELECT_WAIT_MS) => {
    if (disposed || isLeader) return;
    if (electTimer !== null) window.clearTimeout(electTimer);
    post({ type: "PING", from: tabId });
    electTimer = window.setTimeout(() => {
      electTimer = null;
      if (!disposed && !leaderId) {
        becomeLeader();
      }
    }, delayMs);
  };

  bc.onmessage = (ev: MessageEvent<BusMessage>) => {
    if (disposed) return;
    const msg = ev.data;
    if (!msg || msg.from === tabId) return;

    switch (msg.type) {
      case "PING":
        if (isLeader) {
          post({ type: "PONG", from: tabId, connected, lastState });
        }
        break;
      case "PONG":
        if (isLeader) {
          // Split-brain tie-breaker: lexicographically smaller tabId stays leader
          if (msg.from < tabId) {
            becomeFollower(msg.from, msg.connected, msg.lastState);
          }
        } else {
          becomeFollower(msg.from, msg.connected, msg.lastState);
        }
        break;
      case "HEARTBEAT":
        if (isLeader) {
          if (msg.from < tabId) {
            becomeFollower(msg.from, msg.connected, null);
          }
        } else {
          if (!leaderId || leaderId === msg.from) {
            leaderId = msg.from;
            lastLeaderSeen = Date.now();
            startWatchdog();
            if (msg.connected && !connected) {
              connected = true;
              callbacks.onOpen();
            } else if (!msg.connected && connected) {
              connected = false;
              callbacks.onError();
            }
          }
        }
        break;
      case "LEADER_BYE":
        if (!isLeader && leaderId === msg.from) {
          leaderId = null;
          scheduleElection(60 + Math.floor(Math.random() * 180));
        }
        break;
      case "SSE_OPEN":
        if (!isLeader) {
          lastLeaderSeen = Date.now();
          connected = true;
          callbacks.onOpen();
        }
        break;
      case "SSE_ERROR":
        if (!isLeader) {
          lastLeaderSeen = Date.now();
          connected = false;
          callbacks.onError();
        }
        break;
      case "SSE_STATE":
        if (!isLeader) {
          lastLeaderSeen = Date.now();
          callbacks.onState(msg.payload);
        }
        break;
      case "SSE_REFRESH":
        if (!isLeader) {
          lastLeaderSeen = Date.now();
          callbacks.onRefresh();
        }
        break;
      case "SSE_LOG":
        if (!isLeader) {
          lastLeaderSeen = Date.now();
          callbacks.onLog(msg.payload);
        }
        break;
    }
  };

  const handleBeforeUnload = () => {
    if (isLeader) {
      post({ type: "LEADER_BYE", from: tabId });
      closeSSE();
    }
  };
  window.addEventListener("beforeunload", handleBeforeUnload);

  scheduleElection(ELECT_WAIT_MS);

  return () => {
    disposed = true;
    window.removeEventListener("beforeunload", handleBeforeUnload);
    if (isLeader) {
      post({ type: "LEADER_BYE", from: tabId });
    }
    clearTimers();
    closeSSE();
    try {
      bc.close();
    } catch {
      // ignore
    }
  };
}
