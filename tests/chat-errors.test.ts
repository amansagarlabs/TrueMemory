import assert from "node:assert/strict";
import test from "node:test";
import { getChatFailureMessage, getHistoryFailureMessage, isAIConfigurationError } from "../frontend/lib/chat-errors";

test("legacy OpenRouter configuration errors use neutral customer messages", () => {
  for (const message of [
    "OpenRouter is not configured on the backend. Check /status and add OPENROUTER_API_KEY",
    "OPENROUTER_API_KEY missing on the backend",
    "No AI provider is configured. Please contact support.",
  ]) {
    assert.equal(isAIConfigurationError(message), true);
    const result = getChatFailureMessage(message, false);
    assert.equal(result, "No AI provider is configured on the server. Please contact the administrator.");
    assert.doesNotMatch(result, /OpenRouter|API_KEY|\.env|restart/);
  }
});

test("provider and policy failures do not instruct customers to configure OpenRouter", () => {
  for (const error of ["Groq model unavailable", "OpenRouter provider unavailable", "no endpoints available matching your guardrail"]) {
    assert.doesNotMatch(getChatFailureMessage(error, false), /OpenRouter|API_KEY|\.env|restart|disable/);
  }
});

test("history fetch failures identify the failed operation without blaming generation", () => {
  const message = getHistoryFailureMessage(new TypeError("Failed to fetch"));
  assert.match(message, /Conversation history could not be loaded/);
  assert.doesNotMatch(message, /Failed to fetch|OpenRouter|API_KEY/);
  assert.match(getHistoryFailureMessage(new Error("Your TrueMemory session expired")), /sign in again/);
});
