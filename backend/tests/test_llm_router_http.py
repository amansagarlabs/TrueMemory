import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth_middleware import AuthContext, get_auth_context
from app.routes import admin, query, chat
from services import llm_router


@pytest.mark.parametrize("path,module", [("/api/v1/query/stream", query), ("/api/chat/stream", chat)])
@pytest.mark.parametrize("selection", [None, "", "auto", "local::local-qwen2.5"])
def test_auto_and_legacy_selections_use_safe_sse(monkeypatch, path, module, selection):
    monkeypatch.setattr(llm_router, "status", lambda: [{"provider": "groq"}])
    async def events(**kwargs):
        assert kwargs["selected_model"] == selection
        raise llm_router.AllProvidersFailed("All AI providers are busy. Please retry.")
        yield

    monkeypatch.setattr(module, "_chat_event_stream", events)
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace())
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        authenticated=True, user={"id": "test-user"}, session_token="test-session")
    response = TestClient(app).post(path, json={
        "question": "hello", "conversation_id": "test-chat", "selected_model": selection})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    data = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert len(data) == 1
    assert data[0]["type"] == "error"
    assert data[0]["message"] == "All AI providers are busy. Please retry."
    assert data[0]["retryable"] is True


@pytest.mark.parametrize("path,module", [("/api/v1/query/stream", query), ("/api/chat/stream", chat)])
def test_unexpected_generator_errors_never_reach_client(monkeypatch, path, module):
    monkeypatch.setattr(llm_router, "status", lambda: [{"provider": "groq"}])
    async def events(**kwargs):
        raise RuntimeError("private-key-and-connection-string")
        yield

    monkeypatch.setattr(module, "_chat_event_stream", events)
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace())
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        authenticated=True, user={"id": "user"}, session_token="session")
    response = TestClient(app).post(path, json={"question": "hi", "conversation_id": "test"})
    assert "private-key" not in response.text
    assert '"retryable": true' in response.text or '"retryable":true' in response.text


@pytest.mark.parametrize("identity,expected", [("anonymous", 401), ("member", 403), ("admin", 200)])
def test_llm_status_requires_existing_admin_auth(monkeypatch, identity, expected):
    from app import auth_middleware
    monkeypatch.setattr(auth_middleware, "get_settings", lambda: SimpleNamespace(
        admin_user_ids=["admin"], admin_emails=[]))
    monkeypatch.setattr(llm_router, "_targets", [llm_router.Target(
        "groq", "https://api.groq.com/openai/v1", "private-test-key", "test-model", "groq#1")])
    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        authenticated=identity != "anonymous", user={"id": identity},
        session_token="test-session" if identity != "anonymous" else None)
    response = TestClient(app).get("/api/admin/llm-status")
    assert response.status_code == expected
    assert "private-test-key" not in response.text
    if expected == 200:
        assert response.json()[0]["provider"] == "groq"
        assert "api_key" not in response.text
