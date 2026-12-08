import asyncio

import httpx
import pytest

from services import model_discovery as discovery


def test_catalog_output_is_ids_only_and_filters_paid_models(monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEYS", "fake-catalog-key")
    client = httpx.AsyncClient

    def handler(request):
        assert request.headers["Authorization"] == "Bearer fake-catalog-key"
        return httpx.Response(200, json={"data": [
            {"id": "example/one:free"}, {"id": "example/two:free"},
            {"id": "example/paid"}, {"id": "fake-catalog-key"},
            {"id": "example/one:free"}, {"id": "unsafe\nline:free"},
        ]})

    monkeypatch.setattr(discovery.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    assert asyncio.run(discovery.run(["openrouter"])) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["example/one:free", "example/two:free"]
    assert captured.err == ""


def test_catalog_rotates_keys_without_logging_them(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "first-test-key,second-test-key")
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(401, text="first-test-key") if len(requests) == 1 else httpx.Response(200, json={"data": [{"id": "test-model"}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await discovery.fetch_models("groq", client)

    assert asyncio.run(run()) == ["test-model"]
    assert len(requests) == 2


def test_catalog_error_hides_response_and_key(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEYS", "private-test-key")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500, text="private-test-key"))) as client:
            return await discovery.fetch_models("cerebras", client)

    with pytest.raises(RuntimeError, match="cerebras: catalog HTTP 500") as error:
        asyncio.run(run())
    assert "private-test-key" not in str(error.value)
