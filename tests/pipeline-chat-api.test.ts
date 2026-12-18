import assert from "node:assert/strict";
import test from "node:test";
import { streamChat, visualizePipeline } from "../frontend/services/api";

function stream(events: object[]) {
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""), {
    headers: { "Content-Type": "text/event-stream" },
  });
}

test("pipeline failures reject instead of being swallowed", async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => stream([{ type: "error", message: "Storage unavailable" }]);
    await assert.rejects(visualizePipeline("doc", () => {}), /Storage unavailable/);
    globalThis.fetch = async () => stream([{ type: "step", id: "milvus", status: "error" }]);
    await assert.rejects(visualizePipeline("doc", () => {}), /preparation failed/);
    globalThis.fetch = async () => stream([{ type: "step", id: "extract", status: "done" }]);
    await assert.rejects(visualizePipeline("doc", () => {}), /before completion/);
    globalThis.fetch = async () => stream([{ type: "complete" }]);
    await visualizePipeline("doc", () => {});
  } finally {
    globalThis.fetch = original;
  }
});

test("date prompts reach the server with workspace scope for durable history", async () => {
  const original = globalThis.fetch;
  let requests = 0;
  try {
    globalThis.fetch = async (input, init) => {
      requests += 1;
      assert.match(String(input), /\/api\/v1\/query\/stream$/);
      const body = JSON.parse(String(init?.body));
      assert.equal(body.workspace_id, "workspace-1");
      assert.equal(body.conversation_id, "conversation-1");
      return stream([{ type: "token", content: "Today" }, { type: "done" }]);
    };
    await streamChat(null, "What is the current date?", "conversation-1", () => {}, null, null, {
      workspaceId: "workspace-1",
    });
    assert.equal(requests, 1);
  } finally {
    globalThis.fetch = original;
  }
});
