import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from services import llm_router as router
from services.providers.router_provider import RouterProvider
from services.llm_provider import CompletionRequest, Message, ToolDefinition


def frame(text="hello", *, done=True):
    data = 'data: ' + json.dumps({"choices": [{"delta": {"content": text}}]}) + '\n\n'
    return data + ('data: [DONE]\n\n' if done else '')


@pytest.fixture(autouse=True)
def configuration(monkeypatch):
    for prefix in router.PROVIDERS.values():
        for suffix in ("API_KEYS", "API_KEY", "MODELS", "MODEL", "BASE_URL"):
            monkeypatch.delenv(f"{prefix[1]}_{suffix}", raising=False)
    monkeypatch.setenv("LLM_PROVIDER_ORDER", "groq,cerebras,openrouter")
    monkeypatch.setenv("GROQ_API_KEYS", "test-groq-key")
    monkeypatch.setenv("GROQ_MODELS", "test-groq-model")
    monkeypatch.setenv("CEREBRAS_API_KEYS", "test-cerebras-key")
    monkeypatch.setenv("CEREBRAS_MODELS", "test-cerebras-model")
    monkeypatch.setenv("OPENROUTER_FREE_ONLY", "true")
    monkeypatch.setattr(router, "time", SimpleNamespace(monotonic=lambda: 100.0))
    router.reset_targets()
    yield
    router.reset_targets()


def mock_http(monkeypatch, handler):
    client = httpx.AsyncClient
    requests = []

    def capture(request):
        requests.append(request)
        return handler(request)

    transport = httpx.MockTransport(capture)
    monkeypatch.setattr(router.httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    return requests


def collect(**kwargs):
    async def run():
        return [event async for event in router.stream_chat([{"role": "user", "content": "hi"}], **kwargs)]
    return asyncio.run(run())


def test_200_stream_and_completion(monkeypatch):
    requests = mock_http(monkeypatch, lambda _: httpx.Response(200, text=frame()))
    assert collect() == [("meta", {"provider": "groq", "model": "test-groq-model"}), ("delta", "hello")]
    assert asyncio.run(router.complete([{"role": "user", "content": "title"}])) == "hello"
    assert len(requests) == 2
    assert router.status()[0]["ok"] == 2


@pytest.mark.parametrize("status,kind,cooldown", [
    (401, "auth:401", 21600), (403, "auth:403", 21600),
    (402, "credits:402", 3600), (429, "rate_limited:429", 37),
    (500, "server:500", 15),
])
def test_http_failure_fails_over(monkeypatch, status, kind, cooldown):
    requests = mock_http(monkeypatch, lambda req: (
        httpx.Response(status, text="private upstream detail", headers={"Retry-After": "37"})
        if req.url.host == "api.groq.com" else httpx.Response(200, text=frame("fallback"))
    ))
    assert collect()[0][1]["provider"] == "cerebras"
    assert [r.url.host for r in requests] == ["api.groq.com", "api.cerebras.ai"]
    health = router.status()[0]
    assert health["last_error"] == kind
    assert health["cooldown_seconds"] == cooldown


def test_timeout_fails_over(monkeypatch):
    def handler(req):
        if req.url.host == "api.groq.com":
            raise httpx.ReadTimeout("secret diagnostic", request=req)
        return httpx.Response(200, text=frame())
    mock_http(monkeypatch, handler)
    assert collect()[0][1]["provider"] == "cerebras"
    assert router.status()[0]["last_error"] == "network"


def test_failover_reaches_openrouter(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEYS", "test-openrouter-key")
    monkeypatch.setenv("OPENROUTER_MODELS", "example/model:free")
    requests = mock_http(monkeypatch, lambda req: httpx.Response(
        200, text=frame()) if req.url.host == "openrouter.ai" else httpx.Response(500))
    assert collect()[0][1]["provider"] == "openrouter"
    assert [r.url.host for r in requests] == ["api.groq.com", "api.cerebras.ai", "openrouter.ai"]


def test_key_failover_within_provider(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "test-key-one,test-key-two")
    requests = mock_http(monkeypatch, lambda req: httpx.Response(401)
                         if req.headers["Authorization"] == "Bearer test-key-one"
                         else httpx.Response(200, text=frame()))
    assert collect()[0][1]["provider"] == "groq"
    assert len(requests) == 2
    assert router.status()[0]["available"] is False
    assert router.status()[1]["ok"] == 1


def test_legacy_completion_helpers_all_use_router(monkeypatch):
    from services import openrouter
    requests = mock_http(monkeypatch, lambda _: httpx.Response(200, text=frame()))

    async def run():
        assert await openrouter.complete_chat_completion(api_key="ignored", model="ignored", messages=[]) == "hello"
        assert [t async for t in openrouter.stream_chat_completion(messages=[])] == ["hello"]
        assert [t async for t in openrouter.stream_ollama_completion(base_url="http://unused", messages=[])] == ["hello"]
        assert [t async for t in openrouter.stream_chat_completion_with_tools(messages=[])] == ["hello"]
        assert await openrouter.complete_chat_completion_with_tools(messages=[]) == {"content": "hello", "tool_calls": []}

    asyncio.run(run())
    assert len(requests) == 5
    assert all(request.url.host == "api.groq.com" for request in requests)


@pytest.mark.parametrize("body", ["", "data: [DONE]\n\n", "data: not-json\n\ndata: [DONE]\n\n"])
def test_empty_response_fails_over(monkeypatch, body):
    mock_http(monkeypatch, lambda req: httpx.Response(200, text=body if req.url.host == "api.groq.com" else frame()))
    assert collect()[0][1]["provider"] == "cerebras"


def test_all_providers_fail_and_one_recovery_probe_is_allowed(monkeypatch, caplog):
    requests = mock_http(monkeypatch, lambda _: httpx.Response(401, text="test-groq-key private error"))
    for _ in range(2):
        with pytest.raises(router.AllProvidersFailed) as caught:
            collect()
        assert "private" not in caught.value.public_message
        assert "test-groq-key" not in caught.value.public_message
    assert len(requests) == 3
    assert "test-groq-key" not in caplog.text
    assert "test-groq-key" not in json.dumps(router.status())
    assert "test-groq-key" not in repr(router._get_targets()[0])


def test_auth_failure_disables_key_across_models(monkeypatch):
    monkeypatch.setenv("GROQ_MODELS", "one,two")
    requests = mock_http(monkeypatch, lambda req: httpx.Response(401) if req.url.host == "api.groq.com" else httpx.Response(200, text=frame()))
    collect()
    assert len(requests) == 2
    assert all(not t["available"] for t in router.status() if t["provider"] == "groq")


class BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield frame("partial", done=False).encode()
        raise httpx.ReadError("private transport error")


@pytest.mark.parametrize("transport_error", [True, False])
def test_midstream_failure_never_splices_another_provider(monkeypatch, transport_error):
    requests = mock_http(monkeypatch, lambda _: httpx.Response(
        200, stream=BrokenStream()) if transport_error else httpx.Response(200, text=frame("partial", done=False)))
    events = []

    async def run():
        async for event in router.stream_chat([]):
            events.append(event)

    with pytest.raises(router.AllProvidersFailed, match="interrupted"):
        asyncio.run(run())
    assert events[-1] == ("delta", "partial")
    assert len(requests) == 1


def test_free_only_and_referer(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER_ORDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEYS", "test-openrouter-key")
    monkeypatch.setenv("OPENROUTER_MODELS", "paid/model,openrouter/free,example/model:free")
    monkeypatch.setenv("OPENROUTER_REFERER", "https://true-memory.vercel.app")
    requests = mock_http(monkeypatch, lambda _: httpx.Response(200, text=frame()))
    assert collect()[0][1]["model"] == "example/model:free"
    assert requests[0].headers["HTTP-Referer"] == "https://true-memory.vercel.app"
    assert len(router.status()) == 1


def test_all_cooling_targets_probe_only_earliest_once(monkeypatch):
    targets = router._get_targets()
    targets[0].cooldown_until = 170
    targets[1].cooldown_until = 130
    requests = mock_http(monkeypatch, lambda _: httpx.Response(200, text=frame()))
    assert collect()[0][1]["provider"] == "cerebras"
    assert len(requests) == 1
    assert targets[1].consecutive_failures == 0
    assert targets[1].available(100)


def test_429_cooldown_is_honored_while_other_target_ready(monkeypatch):
    requests = mock_http(monkeypatch, lambda request: httpx.Response(429, headers={"Retry-After": "90"})
                         if request.url.host == "api.groq.com" else httpx.Response(200, text=frame()))
    collect()
    collect()
    assert [request.url.host for request in requests] == ["api.groq.com", "api.cerebras.ai", "api.cerebras.ai"]
    assert router.status()[0]["cooldown_seconds"] == 90


@pytest.mark.parametrize("code,detail,cooldown", [(400, "unknown model", 300), (404, "model removed", 300), (422, "invalid input", 0)])
def test_bad_model_fails_over(monkeypatch, code, detail, cooldown):
    mock_http(monkeypatch, lambda request: httpx.Response(code, text=detail)
              if request.url.host == "api.groq.com" else httpx.Response(200, text=frame()))
    assert collect()[0][1]["provider"] == "cerebras"
    assert router.status()[0]["cooldown_seconds"] == cooldown


def test_sse_error_object_is_retryable(monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, text='data: {"error":{"message":"unavailable"}}\n\n')
              if request.url.host == "api.groq.com" else httpx.Response(200, text=frame()))
    assert collect()[0][1]["provider"] == "cerebras"
    assert router.status()[0]["last_error"] == "upstream_error"


def test_server_backoff_doubles_caps_and_success_resets(monkeypatch):
    target = router._get_targets()[0]
    for expected in [15, 30, 60, 120, 240, 300, 300]:
        router._mark_failed(target, router._classify(500, {}, "temporary"))
        assert target.cooldown_until == 100 + expected
    router._mark_ok(target)
    assert target.consecutive_failures == 0
    router._mark_failed(target, router._classify(500, {}, "temporary"))
    assert target.cooldown_until == 115


def test_failure_logs_redact_keys_jwts_and_db_urls(monkeypatch, caplog):
    target = router._get_targets()[0]
    monkeypatch.setenv("POSTGRES_PASSWORD", "database-password")
    diagnostic = "test-groq-key eyJabc.def.ghi postgresql://user:database-password@db:5432/name " + "x" * 300
    router._mark_failed(target, router._classify(500, {}, diagnostic))
    record = caplog.records[-1]
    assert len(record.args[-1]) <= 200
    assert "test-groq-key" not in record.getMessage()
    assert "eyJabc.def.ghi" not in record.getMessage()
    assert "postgresql://" not in record.getMessage()


def test_no_targets_warns_and_returns_public_error(monkeypatch, caplog):
    monkeypatch.setenv("LLM_PROVIDER_ORDER", "openrouter")
    router.warn_if_unconfigured()
    assert "No LLM targets configured" in caplog.text
    with pytest.raises(router.AllProvidersFailed, match="No AI provider"):
        collect()


def test_retry_after_http_date_and_bounds():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime
    headers = {"retry-after": format_datetime(datetime.now(timezone.utc) + timedelta(seconds=90))}
    assert 88 <= router._retry_after(headers) <= 90
    assert router._classify(429, {"retry-after": "999999"}, "").cooldown == 21600


def test_router_preserves_fragmented_memory_tool_calls(monkeypatch):
    deltas = [
        {"tool_calls": [{"index": 0, "id": "call-1", "function": {"name": "memory_search", "arguments": '{"query":'}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": '"project"}'}}]},
    ]
    body = ''.join('data: ' + json.dumps({"choices": [{"delta": delta}]}) + '\n\n' for delta in deltas) + 'data: [DONE]\n\n'
    mock_http(monkeypatch, lambda _: httpx.Response(200, text=body))
    provider = RouterProvider()

    async def run():
        request = CompletionRequest(model="legacy", messages=[Message(role="user", content="hi")],
                                    tools=[ToolDefinition(name="memory_search", description="search", parameters={})])
        return [item async for item in provider.stream_with_tools(request)]

    result = asyncio.run(run())
    assert result[0][0].name == "memory_search"
    assert result[0][0].arguments == {"query": "project"}
    assert provider.metadata[0]["provider"] == "groq"


def test_router_runs_existing_memory_tool_loop(monkeypatch):
    from services.tool_calling_loop import run_tool_calling_loop
    from services.agent_memory_tools import MemoryContext
    call = {"index": 0, "id": "call-1", "type": "function",
            "function": {"name": "memory_search", "arguments": '{"query":"project"}'}}
    tool_body = 'data: ' + json.dumps({"choices": [{"delta": {"tool_calls": [call]}}]}) + '\n\ndata: [DONE]\n\n'

    def handler(req):
        messages = json.loads(req.content)["messages"]
        return httpx.Response(200, text=frame("answer after memory") if messages[-1]["role"] == "tool" else tool_body)

    requests = mock_http(monkeypatch, handler)

    async def run():
        return [event async for event in run_tool_calling_loop(
            provider=RouterProvider(), model="auto", messages=[Message(role="user", content="hi")],
            context=MemoryContext(user_id="user", conversation_id="conversation"),
            tools=[ToolDefinition(name="memory_search", description="search", parameters={})],
        )]

    events = asyncio.run(run())
    assert "answer after memory" in events
    assert any(isinstance(event, dict) and event.get("tool_started") == "memory_search" for event in events)
    assert len(requests) == 2


def test_memory_extraction_uses_router_without_legacy_credentials(monkeypatch):
    from services.memory_extraction import extract_memories
    requests = mock_http(monkeypatch, lambda _: httpx.Response(200, text=frame("[]")))
    asyncio.run(extract_memories("A test memory", api_key=None, model=None))
    assert len(requests) == 1
    assert requests[0].url.host == "api.groq.com"
