"""Read provider catalogs. Stdout contains model IDs only; never credentials."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import sys

import httpx
from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parents[1]
from services.llm_router import PROVIDERS
from services.safe_logging import redact_text


async def fetch_models(provider: str, client: httpx.AsyncClient) -> list[str]:
    base, prefix = PROVIDERS[provider]
    base = os.getenv(f"{prefix}_BASE_URL", base).rstrip("/")
    keys = [key.strip() for key in (os.getenv(f"{prefix}_API_KEYS") or os.getenv(f"{prefix}_API_KEY", "")).split(",") if key.strip()]
    if not keys and provider != "openrouter":
        raise RuntimeError(f"{provider}: missing API key")
    for index, key in enumerate(keys or [None]):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            response = await client.get(f"{base}/models", headers=headers)
        except httpx.HTTPError:
            raise RuntimeError(f"{provider}: catalog request failed") from None
        if response.status_code in {401, 403, 429} and index + 1 < len(keys):
            continue
        if response.status_code != 200:
            raise RuntimeError(f"{provider}: catalog HTTP {response.status_code}")
        try:
            entries = response.json()["data"]
            if not isinstance(entries, list):
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise RuntimeError(f"{provider}: invalid catalog response") from None
        ids = {entry.get("id") for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str)}
        return sorted(model for model in ids if model and not any(char.isspace() for char in model)
                      and redact_text(model, secrets=keys) == model
                      and (provider != "openrouter" or model.endswith(":free")))
    return []


async def run(providers: list[str]) -> int:
    failed = False
    async with httpx.AsyncClient(timeout=20.0) as client:
        for provider in providers:
            try:
                for model in await fetch_models(provider, client):
                    print(model)
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                failed = True
    return int(failed)


def main() -> int:
    # Existing process variables win; secrets are never passed as CLI arguments.
    load_dotenv(BACKEND.parent / ".env")
    load_dotenv(BACKEND / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=list(PROVIDERS), action="append")
    args = parser.parse_args()
    return asyncio.run(run(args.provider or list(PROVIDERS)))


if __name__ == "__main__":
    raise SystemExit(main())
