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

/** 删除对话（服务端为软删除）：立即阻断访问，并取消未完成执行。 */
export async function deleteConversation(publicId: string): Promise<void> {
  await apiRequest<void>(`/api/v1/conversations/${publicId}`, { method: "DELETE" });
}

export type MessagePageQuery = {
  afterSequence?: number;
  beforeSequence?: number;
  limit?: number;
};

/**
 * 按顺序号游标分页读取消息（后端恒按 sequence 升序返回）。
 * 不传游标取最新一页；beforeSequence 向前回溯；afterSequence 增量拉取。
 */
export async function listMessages(
  publicId: string,
  query: MessagePageQuery = {},
): Promise<Message[]> {
  const params = new URLSearchParams();
  if (query.afterSequence !== undefined) {
    params.set("after_sequence", String(query.afterSequence));
  }
  if (query.beforeSequence !== undefined) {
    params.set("before_sequence", String(query.beforeSequence));
  }
  if (query.limit !== undefined) {
    params.set("limit", String(query.limit));
  }
  const search = params.toString();
  return apiRequest<Message[]>(
    `/api/v1/conversations/${publicId}/messages${search ? `?${search}` : ""}`,
  );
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
