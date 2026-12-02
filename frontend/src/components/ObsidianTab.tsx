"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  BookOpen,
  FileText,
  FolderOpen,
  Plus,
  RefreshCw,
  Save,
  Search,
} from "lucide-react";
import {
  fetchObsidianOverview,
  readObsidianNote,
  updateObsidianConfig,
  writeObsidianNote,
} from "@/lib/api";
import type { ObsidianNoteEntry } from "@/lib/types";

interface ObsidianTabProps {
  onError: (err: unknown) => void;
}

export function ObsidianTab({ onError }: ObsidianTabProps) {
  const [enabled, setEnabled] = useState(true);
  const [vaultPath, setVaultPath] = useState("");
  const [maxChars, setMaxChars] = useState("4000");
  const [notes, setNotes] = useState<ObsidianNoteEntry[]>([]);
  const [search, setSearch] = useState("");
  const [selectedPath, setSelectedPath] = useState("Handoffs/Latest-Handoff.md");
  const [noteContent, setNoteContent] = useState("");
  const [newNoteName, setNewNoteName] = useState("");
  const [loading, setLoading] = useState(true);
  const [savingNote, setSavingNote] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [feedback, setFeedback] = useState<{
    type: "ok" | "err";
    text: string;
  } | null>(null);

  const loadNote = useCallback(
    async (path: string) => {
      try {
        const res = await readObsidianNote(path);
        setSelectedPath(res.path);
        setNoteContent(res.content);
      } catch (err) {
        onError(err);
      }
    },
    [onError]
  );

  const loadOverview = useCallback(
    async (queryText = "") => {
      setLoading(true);
      try {
        const res = await fetchObsidianOverview(queryText);
        setEnabled(res.obsidian_enabled);
        setVaultPath(res.obsidian_vault_path);
        setMaxChars(String(res.obsidian_max_context_chars));
        setNotes(res.notes);
        if (res.notes.length > 0) {
          const preferred =
            res.notes.find((n) => n.path === selectedPath)?.path ||
            res.notes.find((n) => n.path === "Handoffs/Latest-Handoff.md")?.path ||
            res.notes[0].path;
          await loadNote(preferred);
        }
      } catch (err) {
        onError(err);
      } finally {
        setLoading(false);
      }
    },
    [loadNote, onError, selectedPath]
  );

  useEffect(() => {
    void loadOverview("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingConfig(true);
    setFeedback(null);
    try {
      const charsNum = Math.min(
        32000,
        Math.max(500, Number.parseInt(maxChars || "4000", 10) || 4000)
      );
      const res = await updateObsidianConfig({
        obsidian_enabled: enabled,
        obsidian_vault_path: vaultPath.trim(),
        obsidian_max_context_chars: charsNum,
      });
      setVaultPath(res.obsidian_vault_path);
      setNotes(res.notes);
      setFeedback({
        type: "ok",
        text: `Obsidian Brain linked to "${res.obsidian_vault_path}". Open this folder as a Vault in Obsidian.`,
      });
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to update Obsidian config",
      });
    } finally {
      setSavingConfig(false);
    }
  };

  const handleSaveNote = async () => {
    if (!selectedPath.trim()) return;
    setSavingNote(true);
    setFeedback(null);
    try {
      await writeObsidianNote(selectedPath, noteContent);
      const overview = await fetchObsidianOverview(search);
      setNotes(overview.notes);
      setFeedback({ type: "ok", text: `Saved [[${selectedPath}]].` });
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to save note",
      });
    } finally {
      setSavingNote(false);
    }
  };

  const handleCreateNote = async () => {
    const clean = newNoteName.trim();
    if (!clean) return;
    const rel = clean.endsWith(".md") ? clean : `${clean}.md`;
    setNewNoteName("");
    const starter = `---\ntags: [shared-brain]\n---\n# ${clean.replace(/\.md$/i, "")}\n\n`;
    try {
      await writeObsidianNote(rel, starter);
      const overview = await fetchObsidianOverview(search);
      setNotes(overview.notes);
      setSelectedPath(rel);
      setNoteContent(starter);
      setFeedback({ type: "ok", text: `Created [[${rel}]].` });
    } catch (err) {
      onError(err);
    }
  };

  return (
    <div className="space-y-6">
      {feedback && (
        <div
          role="status"
          className={`rounded-xl border px-4 py-3 text-xs font-medium ${
            feedback.type === "ok"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200"
              : "border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-200"
          }`}
        >
          {feedback.text}
        </div>
      )}

      {/* Vault Settings */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-3 flex items-center gap-2">
          <BookOpen className="h-4 w-4 text-indigo-500" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
            Shared Obsidian Brain Vault
          </h2>
        </div>
        <p className="mb-4 text-xs text-slate-500 dark:text-slate-400">
          Every configured AI (Grok, Gemini API, OpenRouter, WebChat) reads this Obsidian vault before answering and writes handoff notes automatically whenever work shifts between models. Point this to any local folder and open it with <strong>Obsidian → Open folder as vault</strong>.
        </p>

        <form onSubmit={handleSaveConfig} className="grid gap-4 text-xs sm:grid-cols-6">
          <label className="space-y-1 sm:col-span-3">
            <span className="flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-300">
              <FolderOpen className="h-3.5 w-3.5" aria-hidden="true" />
              Obsidian Vault Folder Path
            </span>
            <input
              type="text"
              value={vaultPath}
              onChange={(e) => setVaultPath(e.target.value)}
              placeholder="e.g. D:\MyObsidianVault (leave empty for default)"
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>

          <label className="space-y-1 sm:col-span-1">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              Max Context Chars
            </span>
            <input
              type="number"
              min={500}
              max={32000}
              step={500}
              value={maxChars}
              onChange={(e) => setMaxChars(e.target.value)}
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>

          <label className="flex cursor-pointer items-center gap-2 self-end rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-medium text-slate-700 sm:col-span-1 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-200">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
              className="h-3.5 w-3.5 rounded text-indigo-600"
            />
            Shared Sync
          </label>

          <div className="flex items-end sm:col-span-1">
            <button
              type="submit"
              disabled={savingConfig}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              <Save className="h-3.5 w-3.5" aria-hidden="true" />
              {savingConfig ? "Saving..." : "Apply"}
            </button>
          </div>
        </form>
      </section>

      {/* Vault Explorer & Note Editor */}
      <div className="grid gap-6 lg:grid-cols-3">
        <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-slate-900 dark:text-white">
              Vault Notes ({notes.length})
            </span>
            <button
              type="button"
              onClick={() => void loadOverview(search)}
              className="rounded-md border border-slate-200 p-1 text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
              aria-label="Refresh vault notes"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>

          <div className="relative mb-3">
            <Search
              className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              type="search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                void fetchObsidianOverview(e.target.value).then((r) =>
                  setNotes(r.notes)
                );
              }}
              placeholder="Search notes..."
              className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
            />
          </div>

          <div className="mb-3 flex gap-1.5">
            <input
              type="text"
              value={newNoteName}
              onChange={(e) => setNewNoteName(e.target.value)}
              placeholder="New note path (e.g. ApiSpec.md)"
              className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950"
            />
            <button
              type="button"
              onClick={() => void handleCreateNote()}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-100 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-200 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              Add
            </button>
          </div>

          <div className="max-h-96 space-y-1 overflow-y-auto">
            {loading ? (
              <div className="h-24 animate-pulse rounded-lg bg-slate-100 dark:bg-slate-800" />
            ) : (
              notes.map((n) => (
                <button
                  key={n.path}
                  type="button"
                  onClick={() => void loadNote(n.path)}
                  className={`flex w-full items-start gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition ${
                    selectedPath === n.path
                      ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/70 dark:text-indigo-200"
                      : "text-slate-700 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800"
                  }`}
                >
                  <FileText className="mt-0.5 h-3.5 w-3.5 shrink-0 opacity-70" aria-hidden="true" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-mono font-medium">
                      {n.path}
                    </div>
                    <div className="truncate text-[10px] opacity-70">
                      {n.preview || "(empty)"}
                    </div>
                  </div>
                </button>
              ))
            )}
          </div>
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-2 dark:border-slate-800 dark:bg-slate-900">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="font-mono text-xs font-semibold text-slate-800 dark:text-slate-200">
              [[{selectedPath}]]
            </div>
            <button
              type="button"
              disabled={savingNote}
              onClick={() => void handleSaveNote()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              <Save className="h-3.5 w-3.5" aria-hidden="true" />
              {savingNote ? "Saving..." : "Save Note"}
            </button>
          </div>
          <textarea
            value={noteContent}
            onChange={(e) => setNoteContent(e.target.value)}
            rows={18}
            className="w-full rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-xs leading-relaxed text-slate-900 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100"
          />
        </section>
      </div>
    </div>
  );
}
