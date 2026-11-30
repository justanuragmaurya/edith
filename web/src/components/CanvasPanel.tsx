import { useEffect, useId, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import mermaid from "mermaid";
import { Code2, Eraser, Eye, FileText, Globe, Plus, Trash2 } from "lucide-react";
import { CanvasDoc } from "../api";

mermaid.initialize({
  startOnLoad: false,
  theme: "dark",
  securityLevel: "strict",
});

function MermaidDiagram({ code, streaming }: { code: string; streaming: boolean }) {
  const reactId = useId().replace(/:/g, "");
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (streaming) return;
    let cancelled = false;
    (async () => {
      try {
        const { svg: rendered } = await mermaid.render(`mmd-${reactId}-${Date.now()}`, code);
        if (!cancelled) {
          setSvg(rendered);
          setFailed(false);
        }
      } catch {
        if (!cancelled) {
          setSvg(null);
          setFailed(true);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [code, reactId, streaming]);

  if (svg && !failed) {
    return (
      <div
        className="my-3 p-3 rounded-lg bg-slate-950/80 border border-slate-800 overflow-x-auto flex justify-center"
        dangerouslySetInnerHTML={{ __html: svg }}
      />
    );
  }

  return (
    <pre className="p-3 rounded-lg bg-slate-950 border border-slate-800 text-xs font-mono text-slate-300 overflow-x-auto">
      <code>{code}</code>
    </pre>
  );
}

interface CanvasPanelProps {
  docs: CanvasDoc[];
  activeDoc: CanvasDoc | null;
  streaming: boolean;
  onSelectDoc: (id: string) => void;
  onSelectVersion: (id: string, version: number) => void;
  onCreateDoc: (title: string, kind: "markdown" | "html", content: string) => Promise<void>;
  onDeleteDoc: (id: string) => Promise<void>;
  onClearAll: () => Promise<void>;
}

export function CanvasPanel({
  docs,
  activeDoc,
  streaming,
  onSelectDoc,
  onSelectVersion,
  onCreateDoc,
  onDeleteDoc,
  onClearAll,
}: CanvasPanelProps) {
  const [showSource, setShowSource] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newKind, setNewKind] = useState<"markdown" | "html">("markdown");
  const [newContent, setNewContent] = useState("");

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!newTitle.trim()) return;
    await onCreateDoc(newTitle.trim(), newKind, newContent);
    setNewTitle("");
    setNewContent("");
    setCreating(false);
  }

  return (
    <div className="flex flex-col h-full bg-slate-900/60 border border-slate-800 rounded-xl overflow-hidden">
      {/* Tabs bar */}
      <div className="flex items-center gap-1 px-2 py-1.5 bg-slate-900 border-b border-slate-800 overflow-x-auto">
        {docs.map((doc) => {
          const isActive = activeDoc?.id === doc.id;
          return (
            <button
              key={doc.id}
              onClick={() => onSelectDoc(doc.id)}
              className={`flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-medium shrink-0 transition ${
                isActive
                  ? "bg-indigo-600/30 text-indigo-200 border border-indigo-500/40"
                  : "text-slate-400 hover:text-slate-200 hover:bg-slate-800"
              }`}
            >
              {doc.kind === "html" ? <Globe className="w-3.5 h-3.5" /> : <FileText className="w-3.5 h-3.5" />}
              <span className="max-w-[140px] truncate">{doc.title}</span>
              <span className="text-[10px] opacity-60">v{doc.current_version}</span>
            </button>
          );
        })}
        <div className="ml-auto flex items-center gap-1 shrink-0">
          {docs.length > 0 && (
            <button
              onClick={() => onClearAll()}
              className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs text-slate-400 hover:text-red-300 hover:bg-red-950/40 shrink-0"
              title="Clear all canvas documents"
            >
              <Eraser className="w-3.5 h-3.5" /> Clear
            </button>
          )}
          <button
            onClick={() => setCreating((v) => !v)}
            className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs text-slate-300 hover:bg-slate-800 shrink-0"
            title="New canvas document"
          >
            <Plus className="w-3.5 h-3.5" /> New
          </button>
        </div>
      </div>

      {/* Inline create form */}
      {creating && (
        <form onSubmit={handleCreate} className="p-3 bg-slate-900/90 border-b border-slate-800 space-y-2">
          <div className="flex gap-2">
            <input
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="Document title..."
              className="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-sm text-white focus:outline-none focus:border-indigo-500"
            />
            <select
              value={newKind}
              onChange={(e) => setNewKind(e.target.value as "markdown" | "html")}
              className="bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-sm text-slate-200"
            >
              <option value="markdown">Markdown</option>
              <option value="html">HTML</option>
            </select>
          </div>
          <textarea
            value={newContent}
            onChange={(e) => setNewContent(e.target.value)}
            rows={3}
            placeholder="Initial content (optional)..."
            className="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-xs font-mono text-slate-200 focus:outline-none focus:border-indigo-500"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setCreating(false)}
              className="px-3 py-1 text-xs text-slate-400 hover:text-white"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="px-3 py-1 text-xs bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg font-medium"
            >
              Create
            </button>
          </div>
        </form>
      )}

      {/* Document toolbar */}
      {activeDoc && (
        <div className="flex items-center justify-between px-3 py-1.5 bg-slate-900/40 border-b border-slate-800 text-xs text-slate-400">
          <div className="flex items-center gap-2">
            <span className="font-medium text-slate-200">{activeDoc.title}</span>
            <span className="px-1.5 py-0.5 rounded bg-slate-800 text-[10px] uppercase">{activeDoc.kind}</span>
            {streaming && (
              <span className="flex items-center gap-1 text-emerald-400">
                <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                Streaming...
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {activeDoc.versions && activeDoc.versions.length > 1 && (
              <select
                value={activeDoc.current_version}
                onChange={(e) => onSelectVersion(activeDoc.id, Number(e.target.value))}
                className="bg-slate-950 border border-slate-700 rounded px-1.5 py-0.5 text-xs text-slate-200"
              >
                {activeDoc.versions.map((v) => (
                  <option key={v} value={v}>
                    v{v}
                  </option>
                ))}
              </select>
            )}
            <button
              onClick={() => setShowSource((s) => !s)}
              className="flex items-center gap-1 px-2 py-0.5 rounded hover:bg-slate-800 text-slate-300"
              title="Toggle source view"
            >
              {showSource ? <Eye className="w-3.5 h-3.5" /> : <Code2 className="w-3.5 h-3.5" />}
              {showSource ? "Preview" : "Source"}
            </button>
            <button
              onClick={() => onDeleteDoc(activeDoc.id)}
              className="p-1 rounded hover:bg-red-950/60 text-slate-400 hover:text-red-400"
              title="Delete document"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Body */}
      <div className="flex-1 overflow-auto p-4">
        {!activeDoc ? (
          <div className="h-full flex flex-col items-center justify-center text-slate-500 text-sm gap-2">
            <FileText className="w-8 h-8 opacity-40" />
            <p>Canvas is empty. Ask EDITH to put a plan, table, or HTML page here.</p>
          </div>
        ) : showSource ? (
          <pre className="text-xs font-mono text-slate-300 whitespace-pre-wrap break-words">
            {activeDoc.content || ""}
          </pre>
        ) : activeDoc.kind === "html" ? (
          <iframe
            title={activeDoc.title}
            sandbox={streaming ? "" : "allow-scripts"}
            srcDoc={activeDoc.sandboxed_html || activeDoc.content || ""}
            className="w-full h-full min-h-[400px] bg-white rounded-lg border border-slate-700"
          />
        ) : (
          <div className="markdown-body max-w-none">
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                code({ className, children, ...props }) {
                  const match = /language-mermaid/.exec(className || "");
                  if (match) {
                    return <MermaidDiagram code={String(children).replace(/\n$/, "")} streaming={streaming} />;
                  }
                  return (
                    <code className={className} {...props}>
                      {children}
                    </code>
                  );
                },
              }}
            >
              {activeDoc.content || "_Empty document_"}
            </ReactMarkdown>
          </div>
        )}
      </div>
    </div>
  );
}
