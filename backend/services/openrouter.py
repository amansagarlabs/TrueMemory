"""Legacy completion signatures backed by the shared LLM failover router.

Credentials and model arguments remain accepted for existing callers, but
targets always come from backend router configuration.
"""

from __future__ import annotations

import json
import re
from services import llm_router
_AFFORDABLE_TOKENS_RE = re.compile(r"can only afford\s+([\d,]+)", re.IGNORECASE)


def _affordable_retry_tokens(message: str, requested: int) -> int | None:
    """Return a conservative retry limit for OpenRouter credit-bound requests."""
    match = _AFFORDABLE_TOKENS_RE.search(message)
    if not match:
        return None
    affordable = int(match.group(1).replace(",", ""))
    # Leave a small margin because provider-side estimates can change between
    # the rejected request and the retry.
    retry_tokens = min(requested - 1, max(1, int(affordable * 0.9)))
    return retry_tokens if retry_tokens < requested else None


def _openrouter_error(response_body: bytes, status_code: int) -> str:
    try:
        error = json.loads(response_body)
        return error.get("error", {}).get("message", response_body.decode())
    except Exception:
        return response_body.decode() or f"OpenRouter error {status_code}"


def _content_text(value: object) -> str:
    """Normalize OpenAI/OpenRouter string or multipart content chunks."""
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""

    parts: list[str] = []
    for item in value:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict):
            text = item.get("text") or item.get("content")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def _normalized_usage(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}

    aliases = {
        "prompt_tokens": ("prompt_tokens", "input_tokens"),
        "completion_tokens": ("completion_tokens", "output_tokens"),
        "total_tokens": ("total_tokens",),
    }
    usage: dict[str, int] = {}
    for normalized_key, keys in aliases.items():
        for key in keys:
            count = value.get(key)
            if isinstance(count, int) and count >= 0:
                usage[normalized_key] = count
                break
    if "total_tokens" not in usage:
        input_tokens = usage.get("prompt_tokens")
        output_tokens = usage.get("completion_tokens")
        if input_tokens is not None and output_tokens is not None:
            usage["total_tokens"] = input_tokens + output_tokens
    return usage


# Compatibility entrypoints: callers retain their signatures while all generation
# uses the configured router. Per-call credentials/model IDs never select targets.
async def stream_chat_completion(*, api_key: str = "", model: str = "auto",
                                 messages: list[dict], max_tokens: int = 2048,
                                 on_usage=None):
    async for kind, value in llm_router.stream_chat(
        messages, max_tokens=max_tokens, on_usage=on_usage,
    ):
        if kind == "delta":
            yield value


async def complete_chat_completion(*, api_key: str = "", model: str = "auto",
                                   messages: list[dict], max_tokens: int = 2048) -> str:
    return await llm_router.complete(messages, max_tokens=max_tokens)


async def stream_chat_completion_with_tools(*, api_key: str = "", model: str = "auto",
                                            messages: list[dict], tools=None,
                                            max_tokens: int = 2048, on_usage=None):
    extra = {"tools": tools, "tool_choice": "auto"} if tools else {}
    async for kind, value in llm_router.stream_chat(
        messages, max_tokens=max_tokens, include_tool_calls=True,
        on_usage=on_usage, **extra,
    ):
        if kind == "delta":
            yield value
        elif kind == "tool_calls":
            yield {"tool_calls": value}


async def complete_chat_completion_with_tools(*, api_key: str = "", model: str = "auto",
                                              messages: list[dict], tools=None,
                                              max_tokens: int = 2048) -> dict:
    content, calls = [], []
    async for value in stream_chat_completion_with_tools(
        messages=messages, tools=tools, max_tokens=max_tokens,
    ):
        if isinstance(value, str):
            content.append(value)
        else:
            calls.extend(value["tool_calls"])
    return {"content": "".join(content), "tool_calls": calls}


async def stream_ollama_completion(*, base_url: str = "", model: str = "auto",
                                   messages: list[dict], max_tokens: int = 2048):
    """Legacy entrypoint; local selections now use the hosted router."""
    async for token in stream_chat_completion(messages=messages, max_tokens=max_tokens):
        yield token
