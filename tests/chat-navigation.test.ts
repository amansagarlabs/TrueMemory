import assert from "node:assert/strict";
import test from "node:test";
import { chatHref } from "../frontend/lib/chat-navigation";

test("new chat preserves the selected workspace without the old conversation", () => {
  assert.equal(chatHref("workspace-2"), "/chat?workspace=workspace-2");
});

test("opening a recent conversation preserves its workspace scope", () => {
  const url = new URL(chatHref("workspace-2", "conversation-1"), "https://example.com");
  assert.equal(url.searchParams.get("workspace"), "workspace-2");
  assert.equal(url.searchParams.get("id"), "conversation-1");
});

test("navigation without a selected workspace remains valid", () => {
  assert.equal(chatHref(), "/chat");
  assert.equal(chatHref(undefined, "conversation-1"), "/chat?id=conversation-1");
});
