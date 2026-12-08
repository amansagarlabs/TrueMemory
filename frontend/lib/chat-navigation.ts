/** Keep workspace scope when changing chat identity. */
export function chatHref(workspaceId?: string, conversationId?: string) {
  const params = new URLSearchParams();
  if (workspaceId) params.set("workspace", workspaceId);
  if (conversationId) params.set("id", conversationId);
  return `/chat${params.size ? `?${params.toString()}` : ""}`;
}
