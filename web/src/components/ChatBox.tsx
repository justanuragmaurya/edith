import { useEffect, useRef, useState } from "react";
import { Send, Sparkles } from "lucide-react";
import { ChatTurn } from "../api";

interface ChatBoxProps {
  turns: ChatTurn[];
  sending: boolean;
  onSend: (text: string) => Promise<void>;
}

export function ChatBox({ turns, sending, onSend }: ChatBoxProps) {
  const [input, setInput] = useState("");
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [turns]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed || sending) return;
    setInput("");
    await onSend(trimmed);
  }

  return (
    <div className="flex flex-col bg-slate-900/70 border border-slate-800 rounded-xl overflow-hidden">
      {turns.length > 0 && (
        <div
          ref={scrollRef}
          className="max-h-48 overflow-y-auto px-3 py-2 space-y-2 border-b border-slate-800 text-xs"
        >
          {turns.map((t, i) => (
            <div key={i} className={`flex flex-col ${t.role === "user" ? "items-end" : "items-start"}`}>
              <div
                className={`px-3 py-1.5 rounded-lg max-w-[88%] ${
                  t.role === "user"
                    ? "bg-indigo-600/30 text-indigo-100 border border-indigo-500/30"
                    : "bg-slate-800 text-slate-200"
                }`}
              >
                {t.text}
              </div>
              {t.tools && t.tools.length > 0 && (
                <span className="text-[10px] text-slate-500 mt-0.5">
                  tools: {t.tools.map((x) => x.name).join(", ")}
                </span>
              )}
            </div>
          ))}
        </div>
      )}
      <form onSubmit={handleSubmit} className="flex items-center gap-2 p-2">
        <Sparkles className="w-4 h-4 text-indigo-400 ml-1 shrink-0" />
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={sending}
          placeholder="Talk to EDITH... (e.g. 'put a launch checklist on the canvas' or 'list agents')"
          className="flex-1 bg-transparent text-sm text-white placeholder-slate-500 focus:outline-none"
        />
        <button
          type="submit"
          disabled={sending || !input.trim()}
          className="flex items-center gap-1 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-xs font-medium text-white transition"
        >
          <Send className="w-3.5 h-3.5" />
          {sending ? "..." : "Send"}
        </button>
      </form>
    </div>
  );
}
