"""Router adapter preserving the native memory tool loop."""
from services import llm_router
from services.llm_provider import (
    LLMProvider, ProviderCapabilities, CompletionResponse,
)


class RouterProvider(LLMProvider):
    def __init__(self):
        # Per-request metadata, never shared across users.
        self.metadata: list[dict] = []

    def name(self):
        return "auto"

    def capabilities(self):
        return {ProviderCapabilities.STREAMING, ProviderCapabilities.TOOL_CALLING,
                ProviderCapabilities.SYSTEM_MESSAGES}

    async def stream_with_tools(self, request):
        extra = {"tools": self.format_tools(request.tools), "tool_choice": "auto"} if request.tools else {}
        async for kind, value in llm_router.stream_chat(
            self.format_messages(request.messages), temperature=request.temperature,
            max_tokens=request.max_tokens, include_tool_calls=True, **extra,
        ):
            if kind == "meta":
                self.metadata.append(value)
            elif kind == "delta":
                yield value
            elif kind == "tool_calls":
                yield self.parse_tool_calls({"tool_calls": value})

    async def stream(self, request):
        async for value in self.stream_with_tools(request):
            if isinstance(value, str):
                yield value

    async def chat_with_tools(self, request):
        content, calls = [], []
        async for value in self.stream_with_tools(request):
            if isinstance(value, str):
                content.append(value)
            else:
                calls.extend(value)
        return CompletionResponse(content="".join(content), tool_calls=calls,
                                  model=self.metadata[-1]["model"] if self.metadata else "auto")

    async def chat(self, request):
        return await self.chat_with_tools(request)
