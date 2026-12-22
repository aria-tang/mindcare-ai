/** 对话 API 与 SSE 流（总文档 §12.3.3 / §20.7）。 */

import { apiRequest } from "../../lib/api/client";
import { streamPost, type SseEvent } from "../../lib/sse";

export type Conversation = {
  public_id: string;
  title: string | null;
  status: string;
  last_message_at: string | null;
  created_at: string | null;
};

export type Message = {
  public_id: string;
  role: "user" | "assistant" | "system";
  content_text: string | null;
  status: string;
  sequence: number;
  created_at: string | null;
};

export async function listConversations(): Promise<Conversation[]> {
  return apiRequest<Conversation[]>("/api/v1/conversations");
}

export async function createConversation(title?: string): Promise<Conversation> {
  return apiRequest<Conversation>("/api/v1/conversations", {
    method: "POST",
    // 创建会话是写操作，后端强制要求幂等键，重试不会产生重复会话
    headers: { "Idempotency-Key": crypto.randomUUID() },
    body: { title: title || null },
  });
}

export async function getConversation(publicId: string): Promise<Conversation> {
  return apiRequest<Conversation>(`/api/v1/conversations/${publicId}`);
}

export async function listMessages(publicId: string): Promise<Message[]> {
  return apiRequest<Message[]>(`/api/v1/conversations/${publicId}/messages`);
}

export async function cancelExecution(publicId: string): Promise<void> {
  await apiRequest<{ execution_id: string; status: string }>(
    `/api/v1/conversations/${publicId}/cancel`,
    { method: "POST" },
  );
}

type StreamHandlers = {
  onEvent: (event: SseEvent) => void;
  signal?: AbortSignal;
};

/**
 * 发送用户消息并消费 SSE。
 * 幂等键保证网络重试不会重复写入同一条用户消息。
 */
export async function sendMessage(
  conversationId: string,
  content: string,
  handlers: StreamHandlers,
): Promise<void> {
  await streamPost(`/api/v1/conversations/${conversationId}/messages`, {
    body: { content, response_mode: "stream", attachments: [], client_message_id: null },
    headers: { "Idempotency-Key": crypto.randomUUID() },
    signal: handlers.signal,
    onEvent: handlers.onEvent,
  });
}
