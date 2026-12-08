import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.routes import chat


@pytest.mark.parametrize("question", ["hi", "What is the current date?"])
@pytest.mark.parametrize("storage_fails", [False, True])
def test_fast_replies_are_saved_before_success(monkeypatch, question, storage_fails):
    user_id, conversation_id, workspace_id = (str(uuid4()) for _ in range(3))
    client = Mock()
    client.recent_messages.return_value = []
    client.list.return_value = []
    client.workspace_search.return_value = []
    monkeypatch.setattr(chat, "MemoryClient", lambda _: client)
    monkeypatch.setattr(chat, "postgres_enabled", lambda _: True)
    monkeypatch.setattr(chat, "resolve_user_id", lambda *_: user_id)
    monkeypatch.setattr(chat, "upsert_workspace", Mock())
    monkeypatch.setattr(chat, "resolve_mentioned_image_attachments", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat, "_selected_provider_model", lambda *a, **kw: ("auto", "auto"))
    ensure = Mock()
    save = Mock(side_effect=RuntimeError("private database error") if storage_fails else ["user-message", "assistant-message"])
    monkeypatch.setattr(chat, "ensure_conversation", ensure)
    monkeypatch.setattr(chat, "save_postgres_message", save)
    settings = SimpleNamespace(environment="production", memory_recent_turns=10, memory_profile_items=10)

    async def collect():
        return [json.loads(frame.removeprefix("data: ")) async for frame in chat._chat_event_stream(
            doc_id=None, workspace_id=workspace_id, project_id=None,
            conversation_type="artifact_chat", workspace_name="Workspace",
            chat_mode=None, fast_mode=False, reply_context=None, prompt_context=None,
            attachment_context=None, image_attachments=[], selected_model=None,
            question=question, conversation_id=conversation_id, user_id=user_id,
            account_profile=None, settings=settings,
        )]

    events = asyncio.run(collect())
    ensure.assert_called_once()
    assert ensure.call_args.kwargs["workspace_id"] == workspace_id
    assert ensure.call_args.kwargs["conversation_id"] == conversation_id
    if storage_fails:
        assert events[-1]["type"] == "error"
        assert events[-1]["retryable"] is True
        assert "private database error" not in str(events)
        assert not any(event["type"] in {"done", "token"} for event in events)
    else:
        assert [call.kwargs["role"] for call in save.call_args_list] == ["user", "assistant"]
        assert save.call_args_list[0].kwargs["content"] == question
        assert events[-1]["type"] == "done"
        assert events[-1]["message_id"] == "assistant-message"
