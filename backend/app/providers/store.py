"""Persistent multi-provider configuration, token accounting, and cooldown/failover store."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.models import (
    ProviderCreateRequest,
    ProviderKind,
    ProviderPreset,
    ProviderPublicView,
    ProviderStatus,
    ProviderUpdateRequest,
)

logger = logging.getLogger(__name__)

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "nvidia": {
        "label": "NVIDIA NIM",
        "kind": "openai_compatible",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "default_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "suggested_models": [
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "minimaxai/minimax-m3.1-flash",
            "nvidia/nemotron-3-ultra-550b-a55b",
            "moonshotai/kimi-k3.1-pro",
            "mistralai/mistral-large-4-1t-a52b",
            "z-ai/glm-5.3-flash",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        ],
        "requires_key": True,
    },
    "grok": {
        "label": "xAI Grok",
        "kind": "openai_compatible",
        "base_url": "https://api.x.ai/v1",
        "default_model": "grok-3-mini",
        "suggested_models": ["grok-3-mini", "grok-3", "grok-2-latest"],
        "requires_key": True,
    },
    "gemini": {
        "label": "Google Gemini API",
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-4-neon",
        "suggested_models": [
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-argon",
            "gemini-4-carbon",
            "gemini-2.5-flash",
        ],
        "requires_key": True,
    },
    "deepseek": {
        "label": "DeepSeek API",
        "kind": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-reasoner",
        "suggested_models": ["deepseek-reasoner", "deepseek-chat"],
        "requires_key": True,
    },
    "groq": {
        "label": "Groq Cloud",
        "kind": "openai_compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile",
        "suggested_models": [
            "llama-3.3-70b-versatile",
            "deepseek-r1-distill-llama-70b",
            "qwen-qwq-32b",
        ],
        "requires_key": True,
    },
    "openrouter": {
        "label": "OpenRouter",
        "kind": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "deepseek/deepseek-v4.1-flash",
        "suggested_models": [
            "deepseek/deepseek-v4.1-flash",
            "google/gemini-3.8-flash",
            "x-ai/grok-4.7",
            "anthropic/claude-sonnet-5.5",
        ],
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI",
        "kind": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "suggested_models": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1", "o4-mini"],
        "requires_key": True,
    },
    "anthropic": {
        "label": "Anthropic API",
        "kind": "anthropic",
        "base_url": "https://api.anthropic.com",
        "default_model": "claude-sonnet-4-20250514",
        "suggested_models": ["claude-sonnet-4-20250514", "claude-3-5-haiku-latest"],
        "requires_key": True,
    },
    "mistral": {
        "label": "Mistral AI",
        "kind": "openai_compatible",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "codestral-latest",
        "suggested_models": ["codestral-latest", "mistral-large-latest", "devstral-small-2505"],
        "requires_key": True,
    },
    "together": {
        "label": "Together AI",
        "kind": "openai_compatible",
        "base_url": "https://api.together.xyz/v1",
        "default_model": "deepseek-ai/DeepSeek-R1",
        "suggested_models": [
            "deepseek-ai/DeepSeek-R1",
            "Qwen/Qwen2.5-Coder-32B-Instruct",
            "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        ],
        "requires_key": True,
    },
    "fireworks": {
        "label": "Fireworks AI",
        "kind": "openai_compatible",
        "base_url": "https://api.fireworks.ai/inference/v1",
        "default_model": "accounts/fireworks/models/deepseek-r1",
        "suggested_models": [
            "accounts/fireworks/models/deepseek-r1",
            "accounts/fireworks/models/qwen2p5-coder-32b-instruct",
        ],
        "requires_key": True,
    },
    "cerebras": {
        "label": "Cerebras",
        "kind": "openai_compatible",
        "base_url": "https://api.cerebras.ai/v1",
        "default_model": "llama-3.3-70b",
        "suggested_models": ["llama-3.3-70b", "qwen-3-32b"],
        "requires_key": True,
    },
    "perplexity": {
        "label": "Perplexity API",
        "kind": "openai_compatible",
        "base_url": "https://api.perplexity.ai",
        "default_model": "sonar-reasoning-pro",
        "suggested_models": ["sonar-reasoning-pro", "sonar-pro"],
        "requires_key": True,
    },
    "ollama": {
        "label": "Ollama (Local)",
        "kind": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "deepseek-r1:14b",
        "suggested_models": ["deepseek-r1:14b", "qwen2.5-coder:14b", "llama3.1:8b"],
        "requires_key": False,
    },
    "custom": {
        "label": "Custom OpenAI-Compatible",
        "kind": "openai_compatible",
        "base_url": "http://127.0.0.1:8080/v1",
        "default_model": "gpt-4o-mini",
        "suggested_models": ["deepseek-ai/deepseek-r1", "qwen2.5-coder:14b"],
        "requires_key": False,
    },
    "webchat": {
        "label": "WebChat Browser Bridge",
        "kind": "webchat",
        "base_url": "",
        "default_model": "web-bridge",
        "suggested_models": ["web-bridge"],
        "requires_key": False,
    },
}


def mask_api_key(key: str) -> str:
    """Return a non-reversible masked display preview of an API key."""
    cleaned = key.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class ProviderRecord:
    """Internal persisted provider record including secret API key."""

    id: str
    name: str
    preset: ProviderPreset
    kind: ProviderKind
    base_url: str
    model: str
    api_key: str = ""
    enabled: bool = True
    priority: int = 10
    token_limit: int = 0
    used_input_tokens: int = 0
    used_output_tokens: int = 0
    requests_count: int = 0
    exhausted: bool = False
    cooldown_until_epoch: float | None = None
    last_error: str | None = None
    last_used_at: str | None = None
    target_site: str | None = None

    @property
    def total_tokens_used(self) -> int:
        return self.used_input_tokens + self.used_output_tokens

    def computed_status(self, now_epoch: float | None = None) -> ProviderStatus:
        if not self.enabled:
            return "disabled"
        now = time.time() if now_epoch is None else now_epoch
        if self.exhausted or (
            self.token_limit > 0 and self.total_tokens_used >= self.token_limit
        ):
            return "exhausted"
        if self.cooldown_until_epoch is not None and self.cooldown_until_epoch > now:
            return "cooldown"
        if self.last_error and self.cooldown_until_epoch is None:
            return "error"
        return "ready"

    def to_public(self, now_epoch: float | None = None) -> ProviderPublicView:
        cooldown_iso: str | None = None
        now = time.time() if now_epoch is None else now_epoch
        if self.cooldown_until_epoch is not None and self.cooldown_until_epoch > now:
            cooldown_iso = datetime.fromtimestamp(self.cooldown_until_epoch, UTC).isoformat()
        return ProviderPublicView(
            id=self.id,
            name=self.name,
            preset=self.preset,
            kind=self.kind,
            base_url=self.base_url,
            model=self.model,
            has_api_key=bool(self.api_key.strip()),
            api_key_masked=mask_api_key(self.api_key),
            enabled=self.enabled,
            priority=self.priority,
            status=self.computed_status(now),
            token_limit=self.token_limit,
            used_input_tokens=self.used_input_tokens,
            used_output_tokens=self.used_output_tokens,
            total_tokens_used=self.total_tokens_used,
            requests_count=self.requests_count,
            cooldown_until=cooldown_iso,
            last_error=self.last_error,
            last_used_at=self.last_used_at,
            target_site=self.target_site,
        )


class ProviderManager:
    """Thread-safe store for ordered AI providers, token accounting, and automatic failover."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        seed_default_webchat: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._data_dir = Path(data_dir)
        self._path = self._data_dir / "providers.json"
        self._providers: dict[str, ProviderRecord] = {}
        self._load_or_seed(seed_default_webchat=seed_default_webchat)

    def _load_or_seed(self, *, seed_default_webchat: bool) -> None:
        with self._lock:
            if self._path.exists():
                try:
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                    items = raw.get("providers", []) if isinstance(raw, dict) else []
                    for item in items:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        rec = ProviderRecord(
                            id=str(item["id"]),
                            name=str(item.get("name", item["id"])),
                            preset=item.get("preset", "custom"),
                            kind=item.get("kind", "openai_compatible"),
                            base_url=str(item.get("base_url", "")),
                            model=str(item.get("model", "")),
                            api_key=str(item.get("api_key", "")),
                            enabled=bool(item.get("enabled", True)),
                            priority=int(item.get("priority", 10)),
                            token_limit=int(item.get("token_limit", 0)),
                            used_input_tokens=int(item.get("used_input_tokens", 0)),
                            used_output_tokens=int(item.get("used_output_tokens", 0)),
                            requests_count=int(item.get("requests_count", 0)),
                            exhausted=bool(item.get("exhausted", False)),
                            cooldown_until_epoch=item.get("cooldown_until_epoch"),
                            last_error=item.get("last_error"),
                            last_used_at=item.get("last_used_at"),
                            target_site=item.get("target_site"),
                        )
                        self._providers[rec.id] = rec
                    if self._providers:
                        return
                except Exception:
                    logger.warning("Failed to load providers.json; seeding default webchat")

            if seed_default_webchat:
                default_rec = ProviderRecord(
                    id="webchat-bridge",
                    name="WebChat Bridge (Browser)",
                    preset="webchat",
                    kind="webchat",
                    base_url="",
                    model="web-bridge",
                    api_key="",
                    enabled=True,
                    priority=1000,
                    token_limit=0,
                )
                self._providers[default_rec.id] = default_rec
                self._persist_locked()

    def _persist_locked(self) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "providers": [
                    asdict(p)
                    for p in sorted(
                        self._providers.values(), key=lambda x: (x.priority, x.name.lower())
                    )
                ]
            },
            indent=2,
            ensure_ascii=False,
        )
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._data_dir),
            prefix=".providers_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            if os.name == "posix":
                os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self._path)
            if os.name == "posix":
                os.chmod(self._path, 0o600)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def list_public(self) -> list[ProviderPublicView]:
        now = time.time()
        with self._lock:
            ordered = sorted(
                self._providers.values(),
                key=lambda p: (p.priority, p.name.lower()),
            )
            return [p.to_public(now) for p in ordered]

    def get(self, provider_id: str) -> ProviderRecord | None:
        with self._lock:
            rec = self._providers.get(provider_id)
            return ProviderRecord(**asdict(rec)) if rec is not None else None

    def create(self, req: ProviderCreateRequest) -> ProviderPublicView:
        preset_meta = PROVIDER_PRESETS.get(req.preset, PROVIDER_PRESETS["custom"])
        kind: ProviderKind = req.kind or preset_meta["kind"]
        base_url = req.base_url.strip() or str(preset_meta["base_url"])
        model = req.model.strip() or str(preset_meta["default_model"])

        with self._lock:
            if req.priority is not None:
                priority = req.priority
            elif kind == "webchat":
                max_prio = max((p.priority for p in self._providers.values()), default=990)
                priority = max(1000, max_prio + 10)
            else:
                api_prios = [
                    p.priority for p in self._providers.values() if p.kind != "webchat"
                ]
                priority = (max(api_prios) + 10) if api_prios else 10
                webchat_recs = sorted(
                    (p for p in self._providers.values() if p.kind == "webchat"),
                    key=lambda p: (p.priority, p.name.lower()),
                )
                if webchat_recs and any(p.priority <= priority for p in webchat_recs):
                    shift_base = max(1000, priority + 100)
                    for idx, wrec in enumerate(webchat_recs):
                        if wrec.priority <= priority or wrec.priority < shift_base + idx * 10:
                            wrec.priority = shift_base + idx * 10
            pid = f"prov_{uuid4().hex[:8]}"
            rec = ProviderRecord(
                id=pid,
                name=req.name.strip(),
                preset=req.preset,
                kind=kind,
                base_url=base_url,
                model=model,
                api_key=req.api_key.strip(),
                enabled=req.enabled,
                priority=priority,
                token_limit=req.token_limit,
                target_site=req.target_site,
            )
            self._providers[pid] = rec
            self._persist_locked()
            return rec.to_public()

    def update(self, provider_id: str, req: ProviderUpdateRequest) -> ProviderPublicView | None:
        with self._lock:
            rec = self._providers.get(provider_id)
            if rec is None:
                return None
            config_changed = False
            if req.name is not None:
                rec.name = req.name.strip()
            if req.preset is not None:
                rec.preset = req.preset
            if req.kind is not None:
                rec.kind = req.kind
            if req.base_url is not None:
                new_base = req.base_url.strip()
                if new_base != rec.base_url:
                    rec.base_url = new_base
                    config_changed = True
            if req.model is not None:
                new_model = req.model.strip()
                if new_model != rec.model:
                    rec.model = new_model
                    config_changed = True
            if req.api_key is not None and req.api_key.strip():
                rec.api_key = req.api_key.strip()
                config_changed = True
            if req.enabled is not None:
                rec.enabled = req.enabled
            if req.priority is not None:
                rec.priority = req.priority
            if req.token_limit is not None:
                rec.token_limit = req.token_limit
                if rec.token_limit == 0 or rec.total_tokens_used < rec.token_limit:
                    rec.exhausted = False
            if req.target_site is not None:
                rec.target_site = req.target_site.strip() or None
            if config_changed:
                rec.last_error = None
                rec.cooldown_until_epoch = None
                if rec.token_limit == 0 or rec.total_tokens_used < rec.token_limit:
                    rec.exhausted = False
            self._persist_locked()
            return rec.to_public()

    def delete(self, provider_id: str) -> bool:
        with self._lock:
            if provider_id not in self._providers:
                return False
            del self._providers[provider_id]
            self._persist_locked()
            return True

    def reorder(self, ordered_ids: list[str]) -> list[ProviderPublicView]:
        with self._lock:
            rank = {pid: idx * 10 for idx, pid in enumerate(ordered_ids)}
            tail_rank = len(ordered_ids) * 10
            for rec in sorted(self._providers.values(), key=lambda p: p.priority):
                if rec.id in rank:
                    rec.priority = rank[rec.id]
                else:
                    rec.priority = tail_rank
                    tail_rank += 10
            self._persist_locked()
            return self.list_public()

    def reset(self, provider_id: str) -> ProviderPublicView | None:
        with self._lock:
            rec = self._providers.get(provider_id)
            if rec is None:
                return None
            rec.used_input_tokens = 0
            rec.used_output_tokens = 0
            rec.requests_count = 0
            rec.exhausted = False
            rec.cooldown_until_epoch = None
            rec.last_error = None
            self._persist_locked()
            return rec.to_public()

    def get_ordered_candidates(self) -> list[ProviderRecord]:
        """Return enabled, non-exhausted, non-cooling providers ordered by priority."""
        now = time.time()
        with self._lock:
            changed = False
            candidates: list[ProviderRecord] = []
            for rec in sorted(
                self._providers.values(),
                key=lambda p: (p.priority, p.name.lower()),
            ):
                if not rec.enabled:
                    continue
                if rec.cooldown_until_epoch is not None and rec.cooldown_until_epoch <= now:
                    rec.cooldown_until_epoch = None
                    rec.last_error = None
                    changed = True
                if rec.computed_status(now) == "ready":
                    candidates.append(ProviderRecord(**asdict(rec)))
            if changed:
                self._persist_locked()
            return candidates

    def record_usage(
        self,
        provider_id: str,
        *,
        input_tokens: int,
        output_tokens: int,
    ) -> tuple[ProviderPublicView | None, bool]:
        """Increment provider token usage and return (view, became_exhausted)."""
        with self._lock:
            rec = self._providers.get(provider_id)
            if rec is None:
                return None, False
            rec.used_input_tokens += max(0, int(input_tokens))
            rec.used_output_tokens += max(0, int(output_tokens))
            rec.requests_count += 1
            rec.last_used_at = _utc_now_iso()
            rec.last_error = None
            rec.cooldown_until_epoch = None
            became_exhausted = False
            if rec.token_limit > 0 and rec.total_tokens_used >= rec.token_limit:
                rec.exhausted = True
                rec.last_error = f"Token limit reached ({rec.total_tokens_used}/{rec.token_limit})."
                became_exhausted = True
            self._persist_locked()
            return rec.to_public(), became_exhausted

    def mark_cooldown(self, provider_id: str, seconds: float, reason: str) -> None:
        with self._lock:
            rec = self._providers.get(provider_id)
            if rec is None:
                return
            rec.cooldown_until_epoch = time.time() + max(5.0, seconds)
            rec.last_error = reason[:400]
            self._persist_locked()

    def mark_exhausted(self, provider_id: str, reason: str) -> None:
        with self._lock:
            rec = self._providers.get(provider_id)
            if rec is None:
                return
            rec.exhausted = True
            rec.last_error = reason[:400]
            self._persist_locked()
