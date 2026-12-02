"""Shared Obsidian Vault memory brain for cross-provider continuity and failover handoffs."""

from __future__ import annotations

import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.storage.redaction import redact_secrets

_DEFAULT_NOTES: dict[str, str] = {
    "00-Index.md": (
        "---\ntags: [ai-bridge, moc]\n---\n"
        "# Shared AI Brain Index\n\n"
        "All configured AI providers (Grok, Gemini, OpenRouter, WebChat) read and write to this "
        "Obsidian vault so work continues seamlessly when tokens run out.\n\n"
        "- [[Architecture]]\n"
        "- [[Decisions]]\n"
        "- [[Tasks]]\n"
        "- [[Handoffs/Latest-Handoff]]\n"
        "- [[Session-Log]]\n"
    ),
    "Architecture.md": (
        "---\ntags: [architecture]\n---\n"
        "# Project Architecture\n\n"
        "Document active modules, endpoints, schemas, and key file paths here so every AI "
        "model immediately understands the codebase.\n"
    ),
    "Decisions.md": (
        "---\ntags: [decisions]\n---\n"
        "# Key Decisions & Conventions\n\n"
        "Record coding conventions, preferred libraries, and constraints here.\n"
    ),
    "Tasks.md": (
        "---\ntags: [tasks]\n---\n"
        "# Active Tasks\n\n"
        "- [ ] Track project goals and handoffs here.\n"
    ),
    "Handoffs/Latest-Handoff.md": (
        "---\ntags: [handoff]\n---\n"
        "# Latest Provider Handoff\n\n"
        "No failover or handoff recorded yet.\n"
    ),
    "Session-Log.md": (
        "---\ntags: [session-log]\n---\n"
        "# AI Session & Failover Log\n\n"
    ),
}

_TOKEN_WORD_RE = re.compile(r"[A-Za-z0-9_/-]{3,}")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _sanitize_filename_segment(value: str, max_len: int = 20) -> str:
    """Sanitize a dynamic label for cross-platform (Windows/POSIX) filenames."""
    cleaned = _SAFE_FILENAME_RE.sub("-", (value or "").strip()).strip(".-_")
    if max_len > 0:
        cleaned = cleaned[:max_len].strip(".-_")
    if (
        not cleaned
        or cleaned.upper() in _WINDOWS_RESERVED_NAMES
        or cleaned.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES
    ):
        return "provider"
    return cleaned


class ObsidianBrain:
    """Thread-safe local Markdown vault synced with Obsidian (`[[wikilinks]]`, YAML frontmatter)."""

    def __init__(self, vault_path: Path | str) -> None:
        self._lock = threading.RLock()
        self._vault_path = Path(vault_path).resolve()
        self.ensure_vault_initialized()

    @property
    def vault_path(self) -> Path:
        with self._lock:
            return self._vault_path

    def set_vault_path(self, new_path: Path | str) -> Path:
        resolved = Path(new_path).resolve()
        with self._lock:
            self._vault_path = resolved
            self.ensure_vault_initialized()
            return self._vault_path

    def ensure_vault_initialized(self) -> None:
        with self._lock:
            self._vault_path.mkdir(parents=True, exist_ok=True)
            for rel, content in _DEFAULT_NOTES.items():
                target = (self._vault_path / rel).resolve()
                if self._vault_path not in target.parents and target != self._vault_path:
                    continue
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")

    def _resolve_note_path(self, rel_path: str) -> Path:
        clean = rel_path.strip().replace("\\", "/").lstrip("/")
        if not clean.lower().endswith(".md"):
            clean = f"{clean}.md"
        candidate = (self._vault_path / clean).resolve()
        root = self._vault_path.resolve()
        if root not in candidate.parents:
            raise ValueError("Note path must stay inside the configured Obsidian vault directory.")
        return candidate

    def list_notes(self, query: str | None = None) -> list[dict[str, Any]]:
        q_lower = (query or "").strip().lower()
        with self._lock:
            self.ensure_vault_initialized()
            items: list[dict[str, Any]] = []
            for md_file in sorted(self._vault_path.rglob("*.md")):
                rel_path = md_file.relative_to(self._vault_path)
                if any(part.startswith(".") for part in rel_path.parts):
                    continue
                rel = rel_path.as_posix()
                try:
                    text = md_file.read_text(encoding="utf-8")
                except OSError:
                    continue
                if q_lower and q_lower not in rel.lower() and q_lower not in text.lower():
                    continue
                stat = md_file.stat()
                items.append(
                    {
                        "path": rel,
                        "size_bytes": stat.st_size,
                        "updated_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
                        "preview": text[:160].replace("\n", " ").strip(),
                    }
                )
            return items

    def read_note(self, rel_path: str) -> str | None:
        with self._lock:
            target = self._resolve_note_path(rel_path)
            if not target.exists():
                return None
            return target.read_text(encoding="utf-8")

    def write_note(self, rel_path: str, content: str) -> dict[str, Any]:
        with self._lock:
            self.ensure_vault_initialized()
            target = self._resolve_note_path(rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {
                "path": target.relative_to(self._vault_path).as_posix(),
                "size_bytes": len(content.encode("utf-8")),
                "updated_at": datetime.now(UTC).isoformat(),
            }

    def build_context_snippet(self, query_text: str, max_chars: int = 4000) -> str:
        """Assemble concise shared Obsidian notes for prompt injection across providers."""
        if max_chars <= 0:
            return ""
        with self._lock:
            self.ensure_vault_initialized()
            priority_paths = [
                "Handoffs/Latest-Handoff.md",
                "Tasks.md",
                "Decisions.md",
                "Architecture.md",
            ]
            query_words = {w.lower() for w in _TOKEN_WORD_RE.findall(query_text or "")}
            extra_scored: list[tuple[int, str, str]] = []
            seen = set(priority_paths)

            for md_file in self._vault_path.rglob("*.md"):
                rel_path = md_file.relative_to(self._vault_path)
                rel = rel_path.as_posix()
                if any(part.startswith(".") for part in rel_path.parts):
                    continue
                if rel in seen or rel in {"00-Index.md", "Session-Log.md"}:
                    continue
                try:
                    txt = md_file.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if not txt:
                    continue
                low = (rel + "\n" + txt).lower()
                score = sum(1 for w in query_words if w in low)
                if score > 0:
                    extra_scored.append((score, rel, txt))

            extra_scored.sort(key=lambda item: item[0], reverse=True)

            chunks: list[str] = []
            budget = max_chars

            def _append_note(rel: str, txt: str) -> None:
                nonlocal budget
                if budget <= 120:
                    return
                block = f"### [[{rel}]]\n{txt.strip()}\n"
                if len(block) > budget:
                    block = block[: max(0, budget - 20)].rstrip() + "\n...[truncated]\n"
                chunks.append(block)
                budget -= len(block) + 1

            for rel in priority_paths:
                content = self.read_note(rel)
                if content and content.strip():
                    _append_note(rel, content)

            for _score, rel, txt in extra_scored[:3]:
                _append_note(rel, txt)

            if not chunks:
                return ""
            return (
                "## Shared Obsidian Brain Context\n"
                "Cross-provider project memory stored in your Obsidian vault:\n\n"
                + "\n".join(chunks)
            )

    def record_failover_handoff(
        self,
        *,
        from_provider: str,
        to_provider: str,
        reason: str,
        last_user_text: str,
    ) -> None:
        """Write an Obsidian handoff note when tokens/quota trigger shifting to the next AI."""
        now_iso = datetime.now(UTC).isoformat()
        ts_slug = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        safe_from = redact_secrets(from_provider)
        safe_to = redact_secrets(to_provider)
        safe_reason = redact_secrets(reason)
        safe_user = redact_secrets(last_user_text or "")
        snippet = safe_user.replace("\n", " ").strip()[:240]
        to_slug = _sanitize_filename_segment(safe_to, max_len=20)
        note_md = (
            f"---\ntags: [handoff, failover]\ncreated: {now_iso}\n"
            f"from: {safe_from}\nto: {safe_to}\n---\n"
            f"# Failover Handoff: {safe_from} -> {safe_to}\n\n"
            f"- **Time (UTC):** {now_iso}\n"
            f"- **Reason:** {safe_reason}\n"
            f"- **Active Request:** {snippet}\n\n"
            f"Continue cleanly from [[Tasks]] and [[Architecture]].\n"
        )
        with self._lock:
            self.write_note("Handoffs/Latest-Handoff.md", note_md)
            self.write_note(f"Handoffs/{ts_slug}-{to_slug}.md", note_md)
            self._append_session_line(
                f"- `{now_iso}` **FAILOVER** `{safe_from}` -> `{safe_to}` ({safe_reason})"
            )

    def record_turn_summary(
        self,
        *,
        provider_name: str,
        model: str,
        last_user_text: str,
        tool_calls: list[dict[str, Any]],
        reply_text: str,
        tokens_in: int,
        tokens_out: int,
    ) -> None:
        """Update Latest-Handoff and Session-Log after meaningful agent tool work."""
        now_iso = datetime.now(UTC).isoformat()
        safe_provider = redact_secrets(provider_name)
        safe_model = redact_secrets(model)
        tool_summaries: list[str] = []
        for tc in tool_calls[:8]:
            name = redact_secrets(str(tc.get("name", "tool")))
            raw_inp = tc.get("input")
            inp = raw_inp if isinstance(raw_inp, dict) else {}
            target = (
                inp.get("file_path")
                or inp.get("path")
                or inp.get("pattern")
                or inp.get("command", "")
            )
            short_target = redact_secrets(str(target)).replace("\n", " ")[:80]
            tool_summaries.append(f"`{name}` ({short_target})" if short_target else f"`{name}`")

        user_short = redact_secrets(last_user_text or "").replace("\n", " ").strip()[:200]
        reply_short = redact_secrets(reply_text or "").replace("\n", " ").strip()[:280]
        tools_line = redact_secrets(
            ", ".join(tool_summaries) if tool_summaries else "none (direct reply)"
        )

        handoff_md = (
            f"---\ntags: [handoff, shared-brain]\nupdated: {now_iso}\n"
            f"provider: {safe_provider}\nmodel: {safe_model}\n---\n"
            f"# Latest Provider State ({safe_provider})\n\n"
            f"- **Last Provider:** `{safe_provider}` (`{safe_model}`)\n"
            f"- **Updated:** {now_iso}\n"
            f"- **Actions Completed:** {tools_line}\n"
            f"- **Outcome Summary:** {reply_short}\n\n"
            f"See also [[Architecture]], [[Decisions]], [[Tasks]], [[Session-Log]].\n"
        )
        with self._lock:
            if tool_calls or len(reply_text) >= 40:
                self.write_note("Handoffs/Latest-Handoff.md", handoff_md)
                self._append_session_line(
                    f"- `{now_iso}` **{safe_provider}** ({tokens_in} in / {tokens_out} out) "
                    f"| tools: {tools_line} | {user_short[:100]}"
                )

    def _append_session_line(self, line: str) -> None:
        existing = self.read_note("Session-Log.md") or _DEFAULT_NOTES["Session-Log.md"]
        lines = existing.splitlines()
        # Keep the log readable (~200 newest entries after header)
        header = lines[:5] if len(lines) >= 5 else lines
        body = lines[5:] if len(lines) >= 5 else []
        body.append(line)
        if len(body) > 200:
            body = body[-200:]
        self.write_note("Session-Log.md", "\n".join([*header, *body]) + "\n")
