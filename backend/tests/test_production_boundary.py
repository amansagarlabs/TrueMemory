import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from psycopg import OperationalError

from app import auth_middleware
from app.auth_middleware import AuthContext, get_auth_context
from app.middleware.exception_handler import register_exception_handlers
from app.middleware.request_boundary import PreflightObservability
from app.routes import auth, chat, health, query
from app.runtime_config import validate_cors_origins
from services import llm_router

ORIGIN = "https://true-memory.vercel.app"
HISTORY = "/api/chat/conversations/test-conversation/messages"


def client_for(*routers):
    api = FastAPI()
    register_exception_handlers(api)
    for router in routers:
        api.include_router(router)
    app = PreflightObservability(CORSMiddleware(
        api, allow_origins=[ORIGIN], allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"],
    ))
    return api, TestClient(app)


def unavailable(*args, **kwargs):
    raise OperationalError("private-database-diagnostic")


@pytest.mark.parametrize("phase", ["login", "session_lookup", "history_user", "history_messages"])
def test_database_outage_is_503_with_cors_and_retry_after(monkeypatch, caplog, phase):
    api, client = client_for(auth.router, chat.router)
    monkeypatch.setattr(auth, "get_settings", lambda: object())
    monkeypatch.setattr(auth, "postgres_enabled", lambda _: True)
    monkeypatch.setattr(chat, "get_settings", lambda: object())
    monkeypatch.setattr(chat, "postgres_enabled", lambda _: True)
    if phase == "login":
        monkeypatch.setattr(auth, "authenticate_user", unavailable)
        response = client.post("/api/auth/login", headers={"Origin": ORIGIN},
                               json={"email": "test@example.com", "password": "test-password"})
    else:
        if phase == "session_lookup":
            monkeypatch.setattr(auth_middleware, "get_user_from_token", unavailable)
        else:
            api.dependency_overrides[get_auth_context] = lambda: AuthContext(
                authenticated=True, user={"id": "user"}, session_token="test-session")
            monkeypatch.setattr(chat, "resolve_user_id", unavailable if phase == "history_user" else lambda *args: "user")
            monkeypatch.setattr(chat, "load_conversation_messages", unavailable)
        response = client.get(HISTORY, headers={"Origin": ORIGIN, "Authorization": "Bearer test-session"})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
    assert response.headers["Access-Control-Allow-Credentials"] == "true"
    assert "private-database-diagnostic" not in response.text
    assert "private-database-diagnostic" not in caplog.text


def test_preflight_is_logged_outside_cors_without_secrets(caplog):
    api, client = client_for()
    with caplog.at_level(logging.INFO, logger="TrueMemory.preflight"):
        response = client.options("/api/v1/query/stream", headers={
            "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
            "X-Request-ID": "preflight-123", "Authorization": "Bearer never-log-this",
        })
    assert response.status_code == 200
    record = next(record for record in caplog.records if record.name == "TrueMemory.preflight")
    assert (record.method, record.path, record.origin, record.status, record.request_id) == (
        "OPTIONS", "/api/v1/query/stream", ORIGIN, 200, "preflight-123")
    assert response.headers["x-request-id"] == "preflight-123"
    assert "never-log-this" not in caplog.text
    assert not hasattr(record, "authorization")


@pytest.mark.parametrize("origin", ["*", "http://example.com", "https://example.com/path",
    "https://example.com?x=1", "https://example.com#part", "https://u:p@example.com",
    "https://localhost", "https://example.com:99999", "", "https://*.vercel.app"])
@pytest.mark.parametrize("environment", ["production", "prod", "staging"])
def test_invalid_production_origins_are_rejected(environment, origin):
    with pytest.raises(RuntimeError):
        validate_cors_origins(environment, [origin])


def test_settings_normalize_prod_and_origins(monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("CORS_ORIGINS", " , https://true-memory.vercel.app/,, https://preview.example.com///, ")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.environment == "production"
        assert settings.cors_origins == [ORIGIN, "https://preview.example.com"]
        validate_cors_origins(settings.environment, settings.cors_origins)
    finally:
        get_settings.cache_clear()


def test_health_never_reads_database_and_readiness_is_generic(monkeypatch):
    monkeypatch.setattr(health, "check_postgres_connection", unavailable)
    monkeypatch.setattr(health, "get_settings", lambda: object())
    _, client = client_for(health.router)
    assert client.get("/health").status_code == 200
    response = client.get("/readiness", headers={"Origin": ORIGIN})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert "private-database-diagnostic" not in response.text


@pytest.mark.parametrize("options", [{"citations_required": True}, {"max_results": 1}, {"max_results": 10}])
def test_unsupported_query_options_are_rejected(monkeypatch, options):
    api, client = client_for(query.router)
    api.dependency_overrides[get_auth_context] = lambda: AuthContext(
        authenticated=True, user={"id": "user"}, session_token="session")
    monkeypatch.setattr(query, "get_settings", lambda: object())
    response = client.post("/api/v1/query/stream", json={"question": "hi", "options": options})
    assert response.status_code == 422


@pytest.mark.parametrize("module,path", [(query, "/api/v1/query/stream"), (chat, "/api/chat/stream")])
def test_missing_router_targets_return_503(monkeypatch, module, path):
    api, client = client_for(module.router)
    api.dependency_overrides[get_auth_context] = lambda: AuthContext(
        authenticated=True, user={"id": "user"}, session_token="session")
    monkeypatch.setattr(module, "get_settings", lambda: object())
    monkeypatch.setattr(llm_router, "status", lambda: [])
    response = client.post(path, json={"question": "hi", "conversation_id": "test"}, headers={"Origin": ORIGIN})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "30"
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN


def test_json_log_redacts_exception_credentials_and_keeps_origin(monkeypatch):
    from app.logging_config import JSONFormatter
    monkeypatch.setenv("GROQ_API_KEYS", "test-key-for-redaction")
    exc = RuntimeError("test-key-for-redaction postgresql://user:pass@db:5432/name eyJabc.def.ghi")
    record = logging.LogRecord("test", logging.ERROR, __file__, 1, "failure", (), (type(exc), exc, None))
    record.origin = ORIGIN
    output = JSONFormatter().format(record)
    assert "test-key-for-redaction" not in output
    assert "postgresql://" not in output
    assert "eyJabc.def.ghi" not in output
    assert json.loads(output)["origin"] == ORIGIN


def test_groq_only_status_does_not_require_openrouter(monkeypatch):
    monkeypatch.setattr(health, "get_settings", lambda: object())
    monkeypatch.setattr(health, "check_postgres_connection", lambda _: {"connected": True, "mode": "postgres"})
    monkeypatch.setattr(llm_router, "status", lambda: [{"provider": "groq", "available": True}])
    _, client = client_for(health.router)
    assert client.get("/health").json()["llm_configured"] is True
    response = client.get("/api/status")
    assert response.status_code == 200
    ai = next(service for service in response.json()["services"] if service["name"] == "AI Integration")
    assert ai["status"] == "operational"
    assert ai["description"] == "Configured providers: Groq"
    assert "OpenRouter" not in response.text


def test_ai_status_reports_missing_router_configuration(monkeypatch):
    monkeypatch.setattr(health, "get_settings", lambda: object())
    monkeypatch.setattr(health, "check_postgres_connection", lambda _: {"connected": True, "mode": "postgres"})
    monkeypatch.setattr(llm_router, "status", lambda: [])
    _, client = client_for(health.router)
    assert client.get("/health").json()["llm_configured"] is False
    ai = next(service for service in client.get("/api/status").json()["services"] if service["name"] == "AI Integration")
    assert ai["status"] == "degraded"
    assert ai["description"] == "No AI provider configured"
