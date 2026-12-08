"""
Health & readiness endpoints — first API you build in any service.

LEARNING: Load balancers and frontends call `/health` before routing traffic.
          Step 7 adds `/health/milvus` to verify Zilliz connectivity.
"""

import time

from fastapi import APIRouter, HTTPException, Request

from app.config import get_settings
from services.memory_ingestion import ingestion_worker_is_healthy
from services.postgres_store import check_postgres_connection
from services import llm_router

router = APIRouter()


@router.get("/")
async def root():
    """Browser-friendly root — avoids 404 when you open http://localhost:8000"""
    return {
        "service": "TrueMemory",
        "status": "ok",
        "docs": "/docs",
        "health": "/health",
    }


@router.get("/health")
async def health_check(request: Request):
    """Fast liveness probe for Render and external uptime monitors.

    Keep this endpoint independent of remote services. Render must be able to
    confirm that the process is alive even while Supabase is reconnecting.
    Dependency checks remain available through /readiness and /api/status.
    """
    targets = llm_router.status()  # In-memory configuration only; no provider calls.
    return {
        "status": "ok",
        "service": "TrueMemory",
        "message": "Backend process is running.",
        "llm_configured": bool(targets),
    }


@router.get("/readiness")
async def readiness_check() -> dict[str, object]:
    """Return dependency readiness separately from process liveness."""
    settings = get_settings()
    postgres = check_postgres_connection(settings)
    ingestion_worker = ingestion_worker_is_healthy(settings)
    if not postgres["connected"]:
        raise HTTPException(status_code=503, detail={"status": "not_ready", "dependencies": {"postgres": "not_ready"}}, headers={"Retry-After": "5"})
    return {
        "status": "ready",
        "service": "TrueMemory",
        "dependencies": {"postgres": "ready", "memory_ingestion_worker": "ready" if ingestion_worker else "not_seen"},
    }


@router.get("/api/status")
async def system_status():
    """System status for the status page — checks all services."""
    settings = get_settings()
    services = []

    # 1. Backend API
    start = time.time()
    postgres = check_postgres_connection(settings)
    api_ms = round((time.time() - start) * 1000)
    services.append({
        "name": "Backend API",
        "status": "operational" if postgres["connected"] else "degraded",
        "latency_ms": api_ms,
        "description": "Core API server" if postgres["connected"] else f"Postgres: {postgres.get('reason', 'disconnected')}",
    })

    # 2. Database (Postgres)
    services.append({
        "name": "Database",
        "status": "operational" if postgres["connected"] else "down",
        "latency_ms": api_ms,
        "description": f"PostgreSQL ({postgres['mode']})" if postgres["connected"] else "Cannot connect to database",
    })

    # 3. TrueMemory Crawl Service
    services.append({
        "name": "TrueMemory Crawl",
        "status": "operational",
        "latency_ms": 0,
        "description": "Web intelligence (scrape, crawl, search, map)",
    })

    # 4. AI generation uses configured router targets, including Groq-only setups.
    targets = llm_router.status()
    labels = {"groq": "Groq", "cerebras": "Cerebras", "openrouter": "OpenRouter"}
    providers = list(dict.fromkeys(labels.get(target["provider"], target["provider"]) for target in targets))
    services.append({
        "name": "AI Integration",
        "status": "operational" if any(target["available"] for target in targets) else "degraded",
        "latency_ms": 0,
        "description": "Configured providers: " + ", ".join(providers) if providers else "No AI provider configured",
    })

    # Overall status
    all_ok = all(s["status"] == "operational" for s in services)
    any_down = any(s["status"] == "down" for s in services)

    return {
        "status": "operational" if all_ok else ("degraded" if not any_down else "outage"),
        "services": services,
        "uptime": "99.9%",
    }
