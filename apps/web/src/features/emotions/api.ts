/** 情绪记录 API（Phase 3 后端契约：/api/v1/emotions）。 */

import { apiRequest } from "../../lib/api/client";

export type EmotionStatus = "candidate" | "active" | "rejected" | "deleted";
export type EmotionSourceType = "conversation" | "user_confirmed" | "manual";

export type EmotionRecord = {
  id: string;
  mood_score: number;
  energy_score: number | null;
  emotion_tags: string[];
  summary: string;
  status: EmotionStatus;
  source_type: EmotionSourceType;
  source_conversation_id: string | null;
  occurred_at: string;
  confirmed_at: string | null;
  version: number;
  created_at: string | null;
  updated_at: string | null;
};

export type EmotionRecordList = {
  items: EmotionRecord[];
  total: number;
  note: string;
};

export type EmotionEvent = {
  id: string;
  event_type: string;
  actor_type: string;
  reason: string | null;
  created_at: string | null;
};

export type EmotionRecordDetail = {
  record: EmotionRecord;
  events: EmotionEvent[];
};

export type EmotionTrend = {
  period: { from: string; to: string; days: number };
  sample_size: number;
  average_mood: number | null;
  average_energy: number | null;
  distribution: Record<string, number>;
  by_day: { date: string; average_mood: number; count: number }[];
  top_tags: { tag: string; count: number }[];
  note: string;
};

export type EmotionPolicy = {
  policy_version: string;
  mood_scale: Record<string, unknown>;
  candidate_note: string;
  trend_note: string;
};

/** 与后端 EmotionTag 枚举保持一致，只做展示用途，不代表临床分类。 */
export const EMOTION_TAGS = [
  "焦虑",
  "低落",
  "疲惫",
  "愤怒",
  "压力",
  "孤独",
  "平静",
  "开心",
] as const;

export type EmotionRecordInput = {
  mood_score: number;
  energy_score?: number | null;
  emotion_tags?: string[];
  summary: string;
  occurred_at?: string | null;
};

export async function getPolicy(): Promise<EmotionPolicy> {
  return apiRequest<EmotionPolicy>("/api/v1/emotions/policy");
}

export async function listRecords(
  params: { status?: EmotionStatus; limit?: number; from?: string; to?: string } = {},
): Promise<EmotionRecordList> {
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  if (params.from) search.set("from", params.from);
  if (params.to) search.set("to", params.to);
  const query = search.toString();
  return apiRequest<EmotionRecordList>(`/api/v1/emotions${query ? `?${query}` : ""}`);
}

export async function listCandidates(limit = 20): Promise<EmotionRecordList> {
  return apiRequest<EmotionRecordList>(`/api/v1/emotions/candidates?limit=${limit}`);
}

/** 保存前必须由用户确认（confirmed: true），否则后端拒绝写入。 */
export async function createRecord(input: EmotionRecordInput): Promise<EmotionRecord> {
  return apiRequest<EmotionRecord>("/api/v1/emotions", {
    method: "POST",
    body: {
      ...input,
      emotion_tags: input.emotion_tags ?? [],
      idempotency_key: crypto.randomUUID(),
      confirmed: true,
    },
  });
}

export async function getRecord(recordId: string): Promise<EmotionRecordDetail> {
  return apiRequest<EmotionRecordDetail>(`/api/v1/emotions/${recordId}`);
}

export async function updateRecord(
  recordId: string,
  input: EmotionRecordInput & { expected_version: number },
): Promise<EmotionRecord> {
  return apiRequest<EmotionRecord>(`/api/v1/emotions/${recordId}`, {
    method: "PATCH",
    body: input,
  });
}

export async function confirmRecord(
  recordId: string,
  expectedVersion?: number,
): Promise<EmotionRecord> {
  return apiRequest<EmotionRecord>(`/api/v1/emotions/${recordId}/confirm`, {
    method: "POST",
    body: { expected_version: expectedVersion ?? null },
  });
}

export async function rejectRecord(
  recordId: string,
  reason?: string,
  expectedVersion?: number,
): Promise<EmotionRecord> {
  return apiRequest<EmotionRecord>(`/api/v1/emotions/${recordId}/reject`, {
    method: "POST",
    body: { reason: reason ?? null, expected_version: expectedVersion ?? null },
  });
}

export async function deleteRecord(recordId: string): Promise<EmotionRecord> {
  return apiRequest<EmotionRecord>(`/api/v1/emotions/${recordId}`, { method: "DELETE" });
}

export async function getTrends(days = 30): Promise<EmotionTrend> {
  return apiRequest<EmotionTrend>(`/api/v1/emotions/trends?days=${days}`);
}
