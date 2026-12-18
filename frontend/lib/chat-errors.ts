export function isAIConfigurationError(message: string) {
  return /(?:openrouter_api_key|openrouter is not configured|no ai provider is configured)/i.test(message);
}

export function getHistoryFailureMessage(error: unknown) {
  const message = error instanceof Error ? error.message : "";
  if (/session expired|unauthenticated/i.test(message)) {
    return getChatFailureMessage(message, false);
  }
  return "Conversation history could not be loaded. Check your connection and try opening the chat again.";
}

export function getImageFailureMessage(message: string) {
  if (/durable storage|file storage/i.test(message)) {
    return "The uploaded image could not be loaded from storage. Please retry shortly.";
  }
  if (/attached image|attachment|each image|attached images/i.test(message)) return message;
  if (/session expired|unauthenticated|no ai provider is configured/i.test(message)) {
    return getChatFailureMessage(message, false);
  }
  return "Image analysis could not be completed. Please retry shortly.";
}

export function getChatFailureMessage(errorMessage: string, isArtifactChat: boolean) {
  const normalized = errorMessage.toLowerCase();

  if (isAIConfigurationError(errorMessage)) {
    return "No AI provider is configured on the server. Please contact the administrator.";
  }

  if (normalized.includes("session expired") || normalized.includes("unauthenticated")) {
    return "Your TrueMemory session has expired. Sign out and sign in again, then retry your message.";
  }
  if (
    normalized.includes("no endpoints available matching your guardrail") ||
    normalized.includes("data policy")
  ) {
    return "This request could not use an approved AI provider. Please contact the administrator.";
  }
  if (
    normalized.includes("provider returned error") ||
    normalized.includes("provider unavailable") ||
    normalized.includes("openrouter") ||
    normalized.includes("model") ||
    normalized.includes("gateway") ||
    normalized.includes("quota") ||
    normalized.includes("credit")
  ) {
    return "The AI provider is temporarily unavailable. Please try again shortly.";
  }
  if (
    normalized.includes("stream ended") ||
    normalized.includes("empty model response") ||
    normalized.includes("no text")
  ) {
    return "The answer stream ended early. Please retry the request.";
  }
  return isArtifactChat
    ? "I hit a backend issue while reading the artifact. Please try again."
    : "I hit a backend issue while answering. Please try again.";
}
