import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  Bell,
  BellRing,
  Check,
  CheckCircle2,
  ExternalLink,
  OctagonX,
  Play,
  ShieldAlert,
  Square,
  Terminal,
  X,
} from "lucide-react";
import {
  AgentRecord,
  ApprovalRecord,
  CanvasDoc,
  ChatTurn,
  CoreEvent,
  HealthInfo,
  apiDelete,
  apiGet,
  apiPost,
  openCoreSocket,
} from "./api";
import { CanvasPanel } from "./components/CanvasPanel";
import { ChatBox } from "./components/ChatBox";

const MODES = ["edith", "steady", "easy", "straight", "reflective"];

const STATUS_BADGE: Record<string, string> = {
  waiting_approval: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  running: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
  starting: "bg-sky-500/20 text-sky-300 border-sky-500/40",
  queued: "bg-slate-700/60 text-slate-300 border-slate-600",
  done: "bg-indigo-500/20 text-indigo-300 border-indigo-500/40",
  failed: "bg-red-500/20 text-red-300 border-red-500/40",
  stopped: "bg-slate-800 text-slate-400 border-slate-700",
};

const STATUS_PRIORITY: Record<string, number> = {
  waiting_approval: 0,
  running: 1,
  starting: 2,
  queued: 3,
  failed: 4,
  done: 5,
  stopped: 6,
};

interface ToastNotice {
  id: string;
  text: string;
  kind: "success" | "error" | "warning";
  agentId?: string | null;
}

function playPingSound(kind: "success" | "error" | "warning") {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    const notes = kind === "success" ? [587.33, 880] : kind === "error" ? [330, 246.94] : [523.25, 659.25];
    notes.forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + i * 0.11);
      gain.gain.setValueAtTime(0.0001, now + i * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.09, now + i * 0.11 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + i * 0.11 + 0.24);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + i * 0.11);
      osc.stop(now + i * 0.11 + 0.26);
    });
    window.setTimeout(() => {
      ctx.close().catch(() => {});
    }, 600);
  } catch {
    // Ignore autoplay / audio context restrictions
  }
}

export function App() {
  const isCanvasOnly = window.location.pathname.startsWith("/canvas");

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [agents, setAgents] = useState<AgentRecord[]>([]);
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([]);
  const [docs, setDocs] = useState<CanvasDoc[]>([]);
  const [activeDoc, setActiveDoc] = useState<CanvasDoc | null>(null);
  const [streamingDocId, setStreamingDocId] = useState<string | null>(null);
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  const [agentLogs, setAgentLogs] = useState<Record<string, string[]>>({});
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [chatSending, setChatSending] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [toasts, setToasts] = useState<ToastNotice[]>([]);
  const [notifPerm, setNotifPerm] = useState<string>(
    typeof Notification !== "undefined" ? Notification.permission : "unsupported"
  );

  // Start agent form
  const [agentKind, setAgentKind] = useState("claude_code");
  const [agentName, setAgentName] = useState("");
  const [agentTask, setAgentTask] = useState("");
  const [agentMsg, setAgentMsg] = useState("");

  const activeDocIdRef = useRef<string | null>(null);
  activeDocIdRef.current = activeDoc?.id ?? null;

  const refreshAll = useCallback(async () => {
    try {
      const [h, ag, ap, cv] = await Promise.all([
        apiGet<HealthInfo>("/api/health"),
        apiGet<AgentRecord[]>("/api/agents"),
        apiGet<ApprovalRecord[]>("/api/approvals?pending=true"),
        apiGet<{ focused_doc_id: string | null; docs: CanvasDoc[] }>("/api/canvas"),
      ]);
      setHealth(h);
      setAgents(ag);
      setApprovals(ap);
      setDocs(cv.docs);
      const validIds = new Set(cv.docs.map((d) => d.id));
      const currentValid =
        activeDocIdRef.current && validIds.has(activeDocIdRef.current)
          ? activeDocIdRef.current
          : null;
      const targetId = currentValid || cv.focused_doc_id || cv.docs[0]?.id || null;
      if (targetId && validIds.has(targetId)) {
        const full = await apiGet<CanvasDoc>(`/api/canvas/${targetId}`);
        setActiveDoc(full);
      } else {
        setActiveDoc(null);
      }
    } catch (err) {
      console.error("Failed to refresh core state:", err);
    }
  }, []);

  useEffect(() => {
    refreshAll();
    // Serialize async WS handlers so canvas.open never races ahead of canvas.replace/canvas.done
    let eventQueue: Promise<void> = Promise.resolve();

    const handleEvent = async (ev: CoreEvent) => {
      try {
        if (ev.type.startsWith("agent.")) {
          if (ev.type === "agent.output" && ev.agent_id) {
            const line = String(ev.payload.text ?? "");
            setAgentLogs((prev) => ({
              ...prev,
              [ev.agent_id!]: [...(prev[ev.agent_id!] || []).slice(-200), line],
            }));
            setAgents((prev) =>
              prev.map((a) => (a.id === ev.agent_id ? { ...a, last_output: line.slice(0, 2000) } : a))
            );
          } else {
            const ag = await apiGet<AgentRecord[]>("/api/agents");
            setAgents(ag);
          }
        } else if (ev.type.startsWith("approval.")) {
          const ap = await apiGet<ApprovalRecord[]>("/api/approvals?pending=true");
          setApprovals(ap);
        } else if (ev.type === "chat.assistant") {
          const text = String(ev.payload.text || "").trim();
          const eventType = String(ev.payload.event_type || "");
          const agentId = ev.payload.agent_id ? String(ev.payload.agent_id) : ev.agent_id || null;
          const tools = Array.isArray(ev.payload.tools)
            ? (ev.payload.tools as Array<{ name: string }>)
            : undefined;
          if (text) {
            setTurns((prev) => [...prev, { role: "assistant", text, tools }]);
            const kind: ToastNotice["kind"] =
              eventType === "agent.failed"
                ? "error"
                : eventType === "approval.requested"
                ? "warning"
                : "success";
            const toastId = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
            setToasts((prev) => [...prev.slice(-3), { id: toastId, text, kind, agentId }]);
            window.setTimeout(() => {
              setToasts((prev) => prev.filter((t) => t.id !== toastId));
            }, 9000);
            playPingSound(kind);
            if (typeof Notification !== "undefined" && Notification.permission === "granted") {
              const title =
                kind === "error"
                  ? "EDITH — Agent Failed"
                  : kind === "warning"
                  ? "EDITH — Approval Needed"
                  : "EDITH — Agent Finished";
              try {
                new Notification(title, { body: text });
              } catch {
                // ignore notification errors
              }
            }
          }
        } else if (ev.type === "persona.changed") {
          setHealth((h) => (h ? { ...h, mode: String(ev.payload.mode) } : h));
        } else if (ev.type === "canvas.open") {
          const docId = String(ev.payload.doc_id);
          const isStreaming = Boolean(ev.payload.streaming);
          setStreamingDocId(isStreaming ? docId : null);
          setActiveDoc({
            id: docId,
            title: String(ev.payload.title || "Untitled"),
            kind: (ev.payload.kind as "markdown" | "html") || "markdown",
            created_by: String(ev.payload.author || "edith"),
            current_version: Number(ev.payload.version || 1),
            pinned: false,
            created_at: ev.created_at,
            updated_at: ev.created_at,
            content: "",
          });
          const cv = await apiGet<{ focused_doc_id: string | null; docs: CanvasDoc[] }>("/api/canvas");
          setDocs(cv.docs);
        } else if (ev.type === "canvas.chunk") {
          const docId = String(ev.payload.doc_id);
          const text = String(ev.payload.text || "");
          setStreamingDocId(docId);
          setActiveDoc((curr) =>
            curr && curr.id === docId ? { ...curr, content: (curr.content || "") + text } : curr
          );
        } else if (ev.type === "canvas.replace") {
          const docId = String(ev.payload.doc_id);
          const content = String(ev.payload.content || "");
          const version = Number(ev.payload.version || 1);
          setActiveDoc((curr) =>
            curr && curr.id === docId ? { ...curr, current_version: version, content } : curr
          );
        } else if (ev.type === "canvas.done") {
          const docId = String(ev.payload.doc_id);
          setStreamingDocId((curr) => (curr === docId ? null : curr));
          const [full, cv] = await Promise.all([
            apiGet<CanvasDoc>(`/api/canvas/${docId}`),
            apiGet<{ focused_doc_id: string | null; docs: CanvasDoc[] }>("/api/canvas"),
          ]);
          setActiveDoc(full);
          setDocs(cv.docs);
        } else if (ev.type === "canvas.error") {
          const docId = String(ev.payload.doc_id || "");
          setStreamingDocId((curr) => (curr === docId ? null : curr));
          setErrorBanner(`Canvas writer error: ${String(ev.payload.message || "Unknown error")}`);
        } else if (ev.type === "canvas.focus") {
          const docId = String(ev.payload.doc_id || "");
          if (docId && docId !== activeDocIdRef.current) {
            const full = await apiGet<CanvasDoc>(`/api/canvas/${docId}`);
            setActiveDoc(full);
          }
        } else if (ev.type === "canvas.close") {
          const closedId = String(ev.payload.doc_id || "");
          const nextId = ev.payload.next_doc_id ? String(ev.payload.next_doc_id) : null;
          setStreamingDocId((curr) => (curr === closedId ? null : curr));
          const cv = await apiGet<{ focused_doc_id: string | null; docs: CanvasDoc[] }>("/api/canvas");
          setDocs(cv.docs);
          if (activeDocIdRef.current === closedId) {
            const fallbackId = nextId || cv.focused_doc_id || cv.docs[0]?.id || null;
            if (fallbackId) {
              const full = await apiGet<CanvasDoc>(`/api/canvas/${fallbackId}`);
              setActiveDoc(full);
            } else {
              setActiveDoc(null);
            }
          }
        } else if (ev.type === "canvas.clear") {
          setStreamingDocId(null);
          setDocs([]);
          setActiveDoc(null);
        }
      } catch (err) {
        console.error("Error handling WS event", ev.type, err);
      }
    };

    const ws = openCoreSocket(
      (ev: CoreEvent) => {
        eventQueue = eventQueue.then(() => handleEvent(ev));
      },
      () => {
        refreshAll();
      }
    );
    return () => ws.close();
  }, [refreshAll]);

  const sortedAgents = useMemo(
    () =>
      [...agents].sort(
        (a, b) => (STATUS_PRIORITY[a.status] ?? 9) - (STATUS_PRIORITY[b.status] ?? 9)
      ),
    [agents]
  );

  const selectedAgent = useMemo(
    () => agents.find((a) => a.id === selectedAgentId) || null,
    [agents, selectedAgentId]
  );

  const canMessageSelectedAgent =
    selectedAgent !== null &&
    (selectedAgent.status === "running" ||
      ((selectedAgent.kind === "claude_code" || selectedAgent.kind === "antigravity") &&
        Boolean(selectedAgent.session_id) &&
        (selectedAgent.status === "done" || selectedAgent.status === "stopped")));

  async function handleSelectDoc(id: string) {
    try {
      await apiPost(`/api/canvas/${id}/focus`);
      const full = await apiGet<CanvasDoc>(`/api/canvas/${id}`);
      setActiveDoc(full);
    } catch (err) {
      setErrorBanner(`Failed to open document: ${String(err)}`);
    }
  }

  async function handleSelectVersion(id: string, version: number) {
    try {
      const full = await apiGet<CanvasDoc>(`/api/canvas/${id}?version=${version}`);
      setActiveDoc({ ...full, current_version: version });
    } catch (err) {
      setErrorBanner(`Failed to load version v${version}: ${String(err)}`);
    }
  }

  async function handleCreateDoc(title: string, kind: "markdown" | "html", content: string) {
    try {
      const created = await apiPost<CanvasDoc>("/api/canvas", { title, kind, content });
      const [cv, full] = await Promise.all([
        apiGet<{ focused_doc_id: string | null; docs: CanvasDoc[] }>("/api/canvas"),
        apiGet<CanvasDoc>(`/api/canvas/${created.id}`),
      ]);
      setDocs(cv.docs);
      setActiveDoc(full);
    } catch (err) {
      setErrorBanner(`Failed to create canvas document: ${String(err)}`);
    }
  }

  async function handleDeleteDoc(id: string) {
    try {
      await apiDelete(`/api/canvas/${id}`);
      const cv = await apiGet<{ focused_doc_id: string | null; docs: CanvasDoc[] }>("/api/canvas");
      setDocs(cv.docs);
      if (cv.docs[0]) {
        setActiveDoc(await apiGet<CanvasDoc>(`/api/canvas/${cv.docs[0].id}`));
      } else {
        setActiveDoc(null);
      }
    } catch (err) {
      setErrorBanner(`Failed to delete document: ${String(err)}`);
    }
  }

  async function handleClearAll() {
    try {
      await apiDelete("/api/canvas");
      setDocs([]);
      setActiveDoc(null);
      setStreamingDocId(null);
    } catch (err) {
      setErrorBanner(`Failed to clear canvas: ${String(err)}`);
    }
  }

  async function handleStartAgent(e: React.FormEvent) {
    e.preventDefault();
    if (!agentTask.trim()) return;
    setErrorBanner(null);
    try {
      const rec = await apiPost<AgentRecord>("/api/agents", {
        kind: agentKind,
        task: agentTask.trim(),
        name: agentName.trim() || undefined,
      });
      setAgentTask("");
      setAgentName("");
      setSelectedAgentId(rec.id);
      setAgents(await apiGet<AgentRecord[]>("/api/agents"));
    } catch (err) {
      setErrorBanner(`Failed to start agent: ${String(err)}`);
    }
  }

  async function handleStopAgent(id: string) {
    try {
      await apiPost(`/api/agents/${id}/stop`);
      setAgents(await apiGet<AgentRecord[]>("/api/agents"));
    } catch (err) {
      setErrorBanner(`Failed to stop agent: ${String(err)}`);
    }
  }

  async function handleMessageAgent(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedAgentId || !agentMsg.trim()) return;
    setErrorBanner(null);
    try {
      await apiPost(`/api/agents/${selectedAgentId}/messages`, { text: agentMsg.trim() });
      setAgentMsg("");
    } catch (err) {
      setErrorBanner(`Failed to message agent: ${String(err)}`);
    }
  }

  async function handleApproval(id: string, decision: "approve" | "deny") {
    try {
      await apiPost(`/api/approvals/${id}`, { decision, decided_by: "dashboard" });
      setApprovals(await apiGet<ApprovalRecord[]>("/api/approvals?pending=true"));
    } catch (err) {
      setErrorBanner(`Failed to submit approval: ${String(err)}`);
    }
  }

  async function handlePersonaChange(mode: string) {
    try {
      await apiPost("/api/persona", { mode });
      setHealth((h) => (h ? { ...h, mode } : h));
    } catch (err) {
      setErrorBanner(`Failed to change persona: ${String(err)}`);
    }
  }

  async function handleStopAll() {
    try {
      await apiPost("/api/stop-all");
      await refreshAll();
    } catch (err) {
      setErrorBanner(`Failed to stop all agents: ${String(err)}`);
    }
  }

  async function handleEnableNotifications() {
    if (typeof Notification === "undefined") return;
    try {
      const res = await Notification.requestPermission();
      setNotifPerm(res);
    } catch {
      // ignore
    }
  }

  async function handleChat(text: string) {
    setTurns((prev) => [...prev, { role: "user", text }]);
    setChatSending(true);
    try {
      const res = await apiPost<{ reply: string; mode: string; tool_calls: Array<{ name: string }> }>(
        "/api/chat",
        { message: text, focused_doc_id: activeDoc?.id ?? null }
      );
      setTurns((prev) => [...prev, { role: "assistant", text: res.reply, tools: res.tool_calls }]);
      if (res.mode) setHealth((h) => (h ? { ...h, mode: res.mode } : h));
    } catch (err) {
      let msg = String(err);
      try {
        const raw = err instanceof Error ? err.message : msg;
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed.detail === "string") msg = parsed.detail;
      } catch {
        // keep raw message
      }
      setTurns((prev) => [
        ...prev,
        { role: "assistant", text: `Couldn't complete that request: ${msg}` },
      ]);
    } finally {
      setChatSending(false);
    }
  }

  if (isCanvasOnly) {
    return (
      <div className="h-screen flex flex-col p-3 gap-3 bg-slate-950">
        <div className="flex items-center justify-between px-1">
          <div className="flex items-center gap-2">
            <span className="font-bold tracking-wide text-indigo-400">EDITH</span>
            <span className="text-xs text-slate-400">Canvas Window</span>
          </div>
          <a href="/" className="text-xs text-slate-400 hover:text-white flex items-center gap-1">
            Dashboard <ExternalLink className="w-3 h-3" />
          </a>
        </div>
        <div className="flex-1 min-h-0">
          <CanvasPanel
            docs={docs}
            activeDoc={activeDoc}
            streaming={streamingDocId !== null && streamingDocId === activeDoc?.id}
            onSelectDoc={handleSelectDoc}
            onSelectVersion={handleSelectVersion}
            onCreateDoc={handleCreateDoc}
            onDeleteDoc={handleDeleteDoc}
            onClearAll={handleClearAll}
          />
        </div>
        <ChatBox turns={turns} sending={chatSending} onSend={handleChat} />
      </div>
    );
  }

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-100">
      {/* Floating completion/alert toasts */}
      {toasts.length > 0 && (
        <div className="fixed top-16 right-4 z-50 flex flex-col gap-2 max-w-sm w-full pointer-events-none">
          {toasts.map((t) => (
            <div
              key={t.id}
              onClick={() => {
                if (t.agentId) setSelectedAgentId(t.agentId);
                setToasts((prev) => prev.filter((x) => x.id !== t.id));
              }}
              className={`pointer-events-auto cursor-pointer flex items-start gap-2.5 p-3 rounded-xl border shadow-xl backdrop-blur text-xs transition ${
                t.kind === "error"
                  ? "bg-red-950/95 border-red-500/50 text-red-100"
                  : t.kind === "warning"
                  ? "bg-amber-950/95 border-amber-500/50 text-amber-100"
                  : "bg-slate-900/95 border-emerald-500/50 text-slate-100"
              }`}
            >
              {t.kind === "error" ? (
                <AlertCircle className="w-4 h-4 text-red-400 shrink-0 mt-0.5" />
              ) : t.kind === "warning" ? (
                <ShieldAlert className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
              ) : (
                <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
              )}
              <div className="flex-1 min-w-0">
                <p className="font-semibold text-[11px] uppercase tracking-wide opacity-80">
                  {t.kind === "error"
                    ? "Agent Failed"
                    : t.kind === "warning"
                    ? "Approval Needed"
                    : "Agent Finished"}
                </p>
                <p className="mt-0.5 leading-snug break-words">{t.text}</p>
              </div>
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  setToasts((prev) => prev.filter((x) => x.id !== t.id));
                }}
                className="p-0.5 rounded hover:bg-white/10 opacity-70 hover:opacity-100"
                title="Dismiss"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Header */}
      <header className="flex items-center justify-between px-5 py-3 border-b border-slate-800 bg-slate-900/80 backdrop-blur">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-indigo-600 flex items-center justify-center font-bold text-white shadow">
            E
          </div>
          <div>
            <h1 className="text-sm font-bold tracking-wide text-white flex items-center gap-2">
              {health?.name || "EDITH"}
              <span className="text-[11px] font-normal px-2 py-0.5 rounded-full bg-slate-800 text-slate-300">
                {health?.brain_model || "qwen/qwen3.8-27b"}
              </span>
              {health && !health.groq_configured && (
                <span className="text-[11px] font-normal px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300">
                  GROQ_API_KEY not set
                </span>
              )}
            </h1>
            <p className="text-[11px] text-slate-400">Voice-first personal assistant &amp; coding agent orchestrator</p>
          </div>
        </div>

        <div className="flex items-center gap-3">
          {notifPerm !== "unsupported" && (
            <button
              onClick={handleEnableNotifications}
              className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs transition ${
                notifPerm === "granted"
                  ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                  : "bg-slate-800 hover:bg-slate-700 text-slate-300"
              }`}
              title={
                notifPerm === "granted"
                  ? "Desktop notifications enabled"
                  : "Enable desktop notifications when agents finish"
              }
            >
              {notifPerm === "granted" ? (
                <BellRing className="w-3.5 h-3.5" />
              ) : (
                <Bell className="w-3.5 h-3.5" />
              )}
              {notifPerm === "granted" ? "Alerts On" : "Enable Alerts"}
            </button>
          )}

          <select
            value={health?.mode || "edith"}
            onChange={(e) => handlePersonaChange(e.target.value)}
            className="bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-slate-200"
            title="Personality mode"
          >
            {MODES.map((m) => (
              <option key={m} value={m}>
                Mode: {m}
              </option>
            ))}
          </select>

          <a
            href="/canvas"
            target="_blank"
            rel="noreferrer"
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-slate-200 transition"
          >
            Canvas Window <ExternalLink className="w-3.5 h-3.5" />
          </a>

          <button
            onClick={handleStopAll}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-red-600/90 hover:bg-red-500 text-xs font-semibold text-white transition"
          >
            <OctagonX className="w-3.5 h-3.5" /> Stop All
          </button>
        </div>
      </header>

      {/* Error banner */}
      {errorBanner && (
        <div className="px-5 py-2 bg-red-950/60 border-b border-red-500/30 flex items-center justify-between text-xs text-red-200">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-red-400 shrink-0" />
            <span>{errorBanner}</span>
          </div>
          <button
            onClick={() => setErrorBanner(null)}
            className="p-1 rounded hover:bg-red-900/60 text-red-300"
            title="Dismiss"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Pending approvals banner */}
      {approvals.length > 0 && (
        <div className="px-5 py-2.5 bg-amber-950/50 border-b border-amber-500/30 space-y-2">
          {approvals.map((ap) => (
            <div key={ap.id} className="flex items-center justify-between text-xs">
              <div className="flex items-center gap-2 text-amber-200">
                <ShieldAlert className="w-4 h-4 text-amber-400" />
                <span>
                  Agent <strong>{ap.agent_id}</strong> requests <code>{ap.action}</code>
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => handleApproval(ap.id, "approve")}
                  className="flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
                >
                  <Check className="w-3.5 h-3.5" /> Approve
                </button>
                <button
                  onClick={() => handleApproval(ap.id, "deny")}
                  className="flex items-center gap-1 px-2.5 py-1 rounded bg-red-600 hover:bg-red-500 text-white font-medium"
                >
                  <X className="w-3.5 h-3.5" /> Deny
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Main 2-column grid */}
      <main className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4 min-h-0">
        {/* Left: Agents & Controls */}
        <section className="lg:col-span-5 flex flex-col gap-4 min-h-0">
          {/* Start Agent Card */}
          <form
            onSubmit={handleStartAgent}
            className="p-3.5 bg-slate-900/60 border border-slate-800 rounded-xl space-y-2.5"
          >
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
                <Play className="w-3.5 h-3.5 text-indigo-400" /> Launch Agent
              </h2>
              <select
                value={agentKind}
                onChange={(e) => setAgentKind(e.target.value)}
                className="bg-slate-950 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200"
              >
                <option value="claude_code">Claude Code</option>
                <option value="antigravity">Antigravity (agy)</option>
                <option value="cli">CLI Subprocess (shell)</option>
              </select>
            </div>
            <div className="flex gap-2">
              <input
                value={agentName}
                onChange={(e) => setAgentName(e.target.value)}
                placeholder="Name (optional)"
                className="w-32 bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-white focus:outline-none focus:border-indigo-500"
              />
              <input
                value={agentTask}
                onChange={(e) => setAgentTask(e.target.value)}
                placeholder={agentKind === "cli" ? "Shell command (e.g. ls -la)" : "Task prompt..."}
                className="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs text-white focus:outline-none focus:border-indigo-500"
              />
              <button
                type="submit"
                className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-xs font-medium text-white"
              >
                Start
              </button>
            </div>
          </form>

          {/* Agents list */}
          <div className="flex-1 overflow-y-auto space-y-2 pr-1">
            <div className="flex items-center justify-between px-1">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
                <Activity className="w-3.5 h-3.5 text-emerald-400" /> Agents ({sortedAgents.length})
              </h2>
            </div>

            {sortedAgents.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500 border border-dashed border-slate-800 rounded-xl">
                No agents yet. Launch one above or ask EDITH in the chat box.
              </div>
            ) : (
              sortedAgents.map((a) => {
                const selected = selectedAgentId === a.id;
                return (
                  <div
                    key={a.id}
                    onClick={() => setSelectedAgentId(a.id)}
                    className={`p-3 rounded-xl border cursor-pointer transition ${
                      selected
                        ? "bg-slate-900 border-indigo-500/50"
                        : "bg-slate-900/40 border-slate-800 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-semibold text-sm text-white truncate">{a.name}</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-400">
                          {a.kind}
                        </span>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <span
                          className={`text-[10px] px-2 py-0.5 rounded-full border font-medium ${
                            STATUS_BADGE[a.status] || STATUS_BADGE.queued
                          }`}
                        >
                          {a.status}
                        </span>
                        {(a.status === "running" || a.status === "starting" || a.status === "queued") && (
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              handleStopAgent(a.id);
                            }}
                            className="p-1 rounded bg-slate-800 hover:bg-red-900/60 text-slate-300 hover:text-red-300"
                            title="Stop agent"
                          >
                            <Square className="w-3 h-3" />
                          </button>
                        )}
                      </div>
                    </div>
                    <p className="text-xs text-slate-400 mt-1 line-clamp-2">{a.task}</p>
                    {a.last_output && (
                      <p className="text-[11px] font-mono text-slate-500 mt-1.5 truncate">
                        {a.last_output}
                      </p>
                    )}
                  </div>
                );
              })
            )}
          </div>

          {/* Selected Agent Live Log */}
          {selectedAgent && (
            <div className="p-3 bg-slate-900/80 border border-slate-800 rounded-xl space-y-2">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-200 flex items-center gap-1.5">
                  <Terminal className="w-3.5 h-3.5 text-emerald-400" /> {selectedAgent.name} Output
                </span>
                <span className="text-[11px] text-slate-500">{selectedAgent.id}</span>
              </div>
              <pre className="h-32 overflow-y-auto bg-slate-950 rounded-lg p-2 text-[11px] font-mono text-slate-300 whitespace-pre-wrap">
                {(agentLogs[selectedAgent.id] || [selectedAgent.last_output || "No output yet."]).join(
                  "\n"
                )}
              </pre>
              {canMessageSelectedAgent && (
                <form onSubmit={handleMessageAgent} className="flex gap-2">
                  <input
                    value={agentMsg}
                    onChange={(e) => setAgentMsg(e.target.value)}
                    placeholder={
                      selectedAgent.status === "running"
                        ? "Send input to running agent..."
                        : "Send follow-up turn to resume session..."
                    }
                    className="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1 text-xs text-white focus:outline-none focus:border-indigo-500"
                  />
                  <button
                    type="submit"
                    className="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-slate-200"
                  >
                    Send
                  </button>
                </form>
              )}
            </div>
          )}
        </section>

        {/* Right: Canvas + EDITH Chat */}
        <section className="lg:col-span-7 flex flex-col gap-3 min-h-[540px]">
          <div className="flex-1 min-h-0">
            <CanvasPanel
              docs={docs}
              activeDoc={activeDoc}
              streaming={streamingDocId !== null && streamingDocId === activeDoc?.id}
              onSelectDoc={handleSelectDoc}
              onSelectVersion={handleSelectVersion}
              onCreateDoc={handleCreateDoc}
              onDeleteDoc={handleDeleteDoc}
              onClearAll={handleClearAll}
            />
          </div>
          <ChatBox turns={turns} sending={chatSending} onSend={handleChat} />
        </section>
      </main>
    </div>
  );
}

export default App;
