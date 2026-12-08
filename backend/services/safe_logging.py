"""Redact credentials before diagnostics reach a log handler or the console."""
import os
import re


def redact_text(value: object, *, secrets=()) -> str:
    text = str(value)
    # Redact whole URLs before replacing individual secrets inside those URLs.
    text = re.sub(r"postgres(?:ql)?://[^\s\"'<>]+", "[REDACTED_DB_URL]", text, flags=re.I)
    known = list(secrets)
    for name, raw in os.environ.items():
        if any(part in name.upper() for part in ("API_KEY", "JWT_SECRET", "PASSWORD", "TOKEN", "CLIENT_SECRET")):
            known.extend(part.strip() for part in raw.split(",") if part.strip())
    for secret in sorted(set(known), key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"postgres(?:ql)?://[^\s\"'<>]+", "[REDACTED_DB_URL]", text, flags=re.I)
    text = re.sub(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+\b", "[REDACTED_JWT]", text)
    text = re.sub(r"\b(?:gsk_|csk-|sk-or-)[\w-]+", "[REDACTED_KEY]", text)
    text = re.sub(r"(?i)\bBearer\s+[^\s\"',}]+", "Bearer [REDACTED]", text)
    return text
