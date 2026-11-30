export interface HealthInfo {
  status: string;
  name: string;
  mode: string;
  brain_model: string;
  writer_model: string;
  groq_configured: boolean;
}

export interface AgentRecord {
  id: string;
  name: string;
  kind: string;
  project_id?: string | null;
  task: string;
  status: "queued" | "starting" | "running" | "waiting_approval" | "done" | "failed" | "stopped";
  session_id?: string | null;
  worktree_path?: string | null;
  character?: string | null;
  created_at: string;
  updated_at: string;
  cost_usd: number;
  last_output: string;
}

export interface ApprovalRecord {
  id: string;
  agent_id: string;
  action: string;
  details: Record<string, unknown>;
  status: "pending" | "approved" | "denied" | "timed_out";
  decided_by?: string | null;
  created_at: string;
}

export interface CanvasDoc {
  id: string;
  title: string;
  kind: "markdown" | "html";
  created_by: string;
  project_id?: string | null;
  current_version: number;
  pinned: boolean;
  created_at: string;
  updated_at: string;
  content?: string | null;
  versions?: number[];
  sandboxed_html?: string;
}

export interface CoreEvent {
  id: string;
  agent_id?: string | null;
  type: string;
  payload: Record<string, unknown>;
  speak: boolean;
  created_at: string;
}

export interface ChatTurn {
  role: "user" | "assistant";
  text: string;
  tools?: Array<{ name: string }>;
}

const API_BASE = "";

export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function apiPost<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function apiDelete<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { method: "DELETE" });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export interface CoreSocketHandle {
  close: () => void;
}

export function openCoreSocket(
  onEvent: (ev: CoreEvent) => void,
  onReconnect?: () => void
): CoreSocketHandle {
  let ws: WebSocket | null = null;
  let closed = false;
  let hasConnectedOnce = false;
  let backoffMs = 1000;
  let timerId: number | null = null;

  const connect = () => {
    if (closed) return;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(`${proto}//${window.location.host}/ws`);
    ws = socket;

    socket.onopen = () => {
      backoffMs = 1000;
      if (hasConnectedOnce && onReconnect) {
        onReconnect();
      }
      hasConnectedOnce = true;
    };

    socket.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data) as CoreEvent;
        if (parsed && parsed.type) onEvent(parsed);
      } catch {
        // ignore non-JSON frames
      }
    };

    socket.onclose = () => {
      if (ws === socket) ws = null;
      if (closed) return;
      timerId = window.setTimeout(() => {
        backoffMs = Math.min(backoffMs * 2, 10000);
        connect();
      }, backoffMs);
    };

    socket.onerror = () => {
      // onclose will schedule reconnect
    };
  };

  // Defer initial connect by 0ms so React StrictMode unmount cancels cleanly without warning
  timerId = window.setTimeout(connect, 0);

  return {
    close: () => {
      closed = true;
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
      if (ws) {
        if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
          ws.close();
        }
        ws = null;
      }
    },
  };
}
