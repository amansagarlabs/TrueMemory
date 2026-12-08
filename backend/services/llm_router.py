"""
llm_router.py - automatic failover across Groq, Cerebras and OpenRouter (:free).

Drop into backend/services/. Needs only `httpx` (already a dependency).

Behaviour
- Providers are tried in priority order (LLM_PROVIDER_ORDER).
- Each (provider, model, key) is a "target" with its own health state.
- On failure the target is put on a cooldown and the next target is tried:
    401/403  -> key disabled 6h        (bad / revoked key)
    402      -> key disabled 1h        (out of credits)
    413/429  -> target cooldown = Retry-After (or 60s), max 6h
    400/404  -> target cooldown 5 min if the error mentions the model, else 0
    5xx / timeout / network -> exponential backoff 15s .. 5min
- Failover only happens BEFORE the first token is sent to the user.
  If a stream dies midway it cannot be silently continued elsewhere,
  so we raise AllProvidersFailed and the caller shows a retry message.

Usage (inside your SSE generator):

    from services.llm_router import stream_chat, AllProvidersFailed

    try:
        async for kind, value in stream_chat(messages, temperature=0.7, max_tokens=1024):
            if kind == "meta":      # {"provider": "...", "model": "..."}
                ...
            elif kind == "delta":   # text chunk
                yield sse("token", {"text": value})
    except AllProvidersFailed as exc:
        yield sse("error", {"message": exc.public_message, "retryable": True})
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import AsyncIterator, Optional

import httpx
from services.safe_logging import redact_text

log = logging.getLogger("llm_router")

PROVIDERS = {
    # name: (default base url, env prefix)
    "groq": ("https://api.groq.com/openai/v1", "GROQ"),
    "cerebras": ("https://api.cerebras.ai/v1", "CEREBRAS"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER"),
}

TIMEOUT = httpx.Timeout(
    connect=5.0,
    read=float(os.getenv("LLM_READ_TIMEOUT", "30")),
    write=10.0,
    pool=5.0,
)


class AllProvidersFailed(Exception):
    def __init__(self, public_message: str, retry_after: Optional[int] = None):
        super().__init__(public_message)
        self.public_message = public_message
        self.retry_after = retry_after


class _Retryable(Exception):
    def __init__(self, kind, status=None, cooldown=None, scope="target", detail=""):
        super().__init__(f"{kind} {status or ''}".strip())
        self.kind = kind
        self.status = status
        self.cooldown = cooldown  # seconds, or None for exponential backoff
        self.scope = scope  # "key" (auth/credits) or "target"
        self.detail = detail


@dataclass
class Target:
    provider: str
    base_url: str
    api_key: str = field(repr=False)
    model: str
    key_id: str  # safe label like "groq#1", never the secret
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    successes: int = 0
    failures: int = 0
    last_error: str = ""

    def ready_at(self) -> float:
        return max(self.cooldown_until, _key_cooldown.get(self.key_id, 0.0))

    def available(self, now: float) -> bool:
        return now >= self.ready_at()


_key_cooldown: dict[str, float] = {}
_targets: Optional[list[Target]] = None


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _build_targets() -> list[Target]:
    order = _csv(os.getenv("LLM_PROVIDER_ORDER", "groq,cerebras,openrouter"))
    free_only = os.getenv("OPENROUTER_FREE_ONLY", "true").strip().lower() != "false"
    out: list[Target] = []
    for name in order:
        if name not in PROVIDERS:
            log.warning("unknown provider in LLM_PROVIDER_ORDER: %s", name)
            continue
        default_base, env = PROVIDERS[name]
        base = os.getenv(f"{env}_BASE_URL", default_base).rstrip("/")
        keys = _csv(os.getenv(f"{env}_API_KEYS") or os.getenv(f"{env}_API_KEY", ""))
        models = _csv(os.getenv(f"{env}_MODELS") or os.getenv(f"{env}_MODEL", ""))
        if not keys or not models:
            log.info("provider %s skipped: missing key or model", name)
            continue
        for model in models:
            if name == "openrouter" and free_only and not model.endswith(":free"):
                log.warning("openrouter model %s skipped: not a :free model", model)
                continue
            for i, key in enumerate(keys, start=1):
                out.append(Target(name, base, key, model, f"{name}#{i}"))
    return out


def _get_targets() -> list[Target]:
    global _targets
    if _targets is None:
        _targets = _build_targets()
        log.info("llm router targets: %s", [(t.provider, t.model, t.key_id) for t in _targets])
    return _targets


def reset_targets() -> None:
    """For tests / hot reload."""
    global _targets
    _targets = None
    _key_cooldown.clear()


def _retry_after(headers) -> Optional[float]:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        seconds = float(raw)
        return seconds if math.isfinite(seconds) else None
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None


def _classify(status: int, headers, text: str) -> _Retryable:
    low = text.lower()
    detail = text[:300]
    if status in (401, 403):
        return _Retryable("auth", status, 6 * 3600, "key", detail)
    if status == 402:
        return _Retryable("credits", status, 3600, "key", detail)
    if status in (413, 429):
        retry_after = _retry_after(headers)
        wait = min(max(60.0 if retry_after is None else retry_after, 5.0), 6 * 3600)
        return _Retryable("rate_limited", status, wait, "target", detail)
    if status in (400, 404, 422):
        return _Retryable("bad_request", status, 300 if "model" in low else 0, "target", detail)
    if status == 408 or status >= 500:
        return _Retryable("server", status, None, "target", detail)
    return _Retryable("http_error", status, 0, "target", detail)


def _mark_ok(t: Target) -> None:
    t.successes += 1
    t.consecutive_failures = 0
    t.last_error = ""
    t.cooldown_until = 0.0
    _key_cooldown.pop(t.key_id, None)
    t.cooldown_until = 0.0
    _key_cooldown.pop(t.key_id, None)


def _mark_failed(t: Target, e: _Retryable) -> None:
    t.failures += 1
    t.consecutive_failures += 1
    t.last_error = f"{e.kind}:{e.status}" if e.status else e.kind
    cooldown = e.cooldown
    if cooldown is None:
        cooldown = min(15 * 2 ** min(t.consecutive_failures - 1, 5), 300)
    until = time.monotonic() + cooldown
    if e.scope == "key":
        _key_cooldown[t.key_id] = until
    else:
        t.cooldown_until = until
    log.warning(
        "llm target failed provider=%s model=%s target=%s kind=%s status=%s cooldown=%ss detail=%s",
        t.provider, t.model, t.key_id, e.kind, e.status, int(cooldown),
        redact_text(e.detail, secrets=[target.api_key for target in _get_targets()])[:200],
    )


def _candidates() -> list[Target]:
    targets = _get_targets()
    if not targets:
        return []
    now = time.monotonic()
    ready = [t for t in targets if t.available(now)]
    # One bounded recovery probe, even when every target is cooling down.
    return ready or [min(targets, key=lambda t: t.ready_at())]


def _wait_hint() -> Optional[int]:
    targets = _get_targets()
    if not targets:
        return None
    now = time.monotonic()
    return max(1, math.ceil(min(t.ready_at() for t in targets) - now))


async def _stream_one(t: Target, payload: dict) -> AsyncIterator[tuple[str, object]]:
    body = {**payload, "model": t.model, "stream": True}
    headers = {"Authorization": f"Bearer {t.api_key}", "Content-Type": "application/json"}
    if t.provider == "openrouter":
        referer = os.getenv("OPENROUTER_REFERER")
        if referer:
            headers["HTTP-Referer"] = referer
        headers["X-Title"] = os.getenv("OPENROUTER_TITLE", "TrueMemory")

    produced = False
    finished = False
    tool_calls: dict[int, dict] = {}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            async with client.stream(
                "POST", f"{t.base_url}/chat/completions", json=body, headers=headers
            ) as resp:
                if resp.status_code != 200:
                    text = (await resp.aread()).decode("utf-8", "replace")
                    raise _classify(resp.status_code, resp.headers, text)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue  # blank lines and ": keep-alive" comments
                    data = line[5:].strip()
                    if data == "[DONE]":
                        finished = True
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("error"):
                        raise _Retryable("upstream_error", detail=str(obj["error"]))
                    if isinstance(obj.get("usage"), dict):
                        yield "usage", obj["usage"]
                    for choice in obj.get("choices") or []:
                        if not isinstance(choice, dict):
                            continue
                        finished = finished or bool(choice.get("finish_reason"))
                        delta = choice.get("delta") or choice.get("message") or {}
                        if not isinstance(delta, dict):
                            raise _Retryable("malformed_response")
                        for fragment in delta.get("tool_calls") or []:
                            if not isinstance(fragment, dict):
                                raise _Retryable("malformed_response")
                            idx = fragment.get("index", 0)
                            if not isinstance(idx, int):
                                raise _Retryable("malformed_response")
                            call = tool_calls.setdefault(idx, {
                                "id": "", "type": "function",
                                "function": {"name": "", "arguments": ""},
                            })
                            if fragment.get("id"):
                                call["id"] = fragment["id"]
                            function = fragment.get("function") or {}
                            if not isinstance(function, dict):
                                raise _Retryable("malformed_response")
                            for key in ("name", "arguments"):
                                value = function.get(key) or ""
                                if not isinstance(value, str):
                                    raise _Retryable("malformed_response")
                                call["function"][key] += value
                        piece = delta.get("content")
                        if isinstance(piece, str) and piece:
                            produced = True
                            yield "delta", piece
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise _Retryable("network", detail=type(exc).__name__)
    if not finished:
        raise _Retryable("interrupted_response")
    if tool_calls and payload.get("tools"):
        produced = True
        yield "tool_calls", list(tool_calls.values())
    if not produced:
        raise _Retryable("empty_response")


async def stream_chat(
    messages: list[dict],
    *,
    temperature: float = 0.7,
    max_tokens: int = 1024,
    include_tool_calls: bool = False,
    on_usage=None,
    **extra,
) -> AsyncIterator[tuple[str, object]]:
    """Yield metadata and text; opt-in tool calls are buffered until complete."""
    candidates = _candidates()
    if not candidates:
        if not _get_targets():
            raise AllProvidersFailed("No AI provider is configured. Please contact support.")
        wait = _wait_hint()
        raise AllProvidersFailed("The AI providers are temporarily unavailable. Please retry later.", wait)

    payload = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens, **extra}

    recovery_probe = len(candidates) == 1 and not candidates[0].available(time.monotonic())
    for t in candidates:
        # A previous target may have disabled this key for all its models.
        if not recovery_probe and not t.available(time.monotonic()):
            continue
        started = False
        try:
            async for kind, piece in _stream_one(t, payload):
                if kind == "usage":
                    if on_usage:
                        on_usage(piece)
                    continue
                if kind == "tool_calls" and not include_tool_calls:
                    continue
                if not started:
                    started = True
                    yield ("meta", {"provider": t.provider, "model": t.model})
                yield (kind, piece)
            _mark_ok(t)
            return
        except _Retryable as exc:
            _mark_failed(t, exc)
            if started:
                raise AllProvidersFailed("The answer was interrupted. Please retry.")
            continue

    wait = _wait_hint()
    if wait and wait < 600:
        raise AllProvidersFailed(
            f"All AI providers are busy right now. Please retry in about {wait} seconds.", wait
        )
    raise AllProvidersFailed("The AI providers are temporarily unavailable. Please retry later.", wait)


async def complete(messages: list[dict], **kwargs) -> str:
    """Non-streaming helper for titles, summaries, memory extraction, etc."""
    parts: list[str] = []
    async for kind, value in stream_chat(messages, **kwargs):
        if kind == "delta":
            parts.append(str(value))
    return "".join(parts)


def status() -> list[dict]:
    """Safe health snapshot for an admin endpoint. Never includes keys."""
    now = time.monotonic()
    return [
        {
            "provider": t.provider,
            "model": t.model,
            "key": t.key_id,
            "available": t.available(now),
            "cooldown_seconds": max(0, int(t.ready_at() - now)),
            "last_error": t.last_error,
            "ok": t.successes,
            "failed": t.failures,
        }
        for t in _get_targets()
    ]


def warn_if_unconfigured() -> None:
    """Validate configuration without making network requests or logging keys."""
    if not _get_targets():
        log.warning(
            "No LLM targets configured. Set provider API_KEYS and MODELS for "
            "Groq, Cerebras, or OpenRouter; OpenRouter free-only models must end in :free."
        )
