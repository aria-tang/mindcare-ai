/** 我的记忆与授权 API（/api/v1/memories、/api/v1/memory/settings、/api/v1/consents）。 */

import { apiRequest } from "../../lib/api/client";

export type MemoryCategory = "preference" | "goal" | "context" | "relationship";

export type MemoryItem = {
  id: string;
  category: MemoryCategory;
  content: string;
  status: string;
  sensitivity: "normal" | "sensitive" | "restricted";
  source_type: string;
  confidence: number | null;
  version: number;
  created_at: string | null;
  updated_at: string | null;
};

export type MemorySettings = {
  extraction_enabled: boolean;
  retrieval_enabled: boolean;
  consent_granted: boolean;
  sensitive_consent_granted: boolean;
  policy_version: string;
};

export const MEMORY_CATEGORY_LABELS: Record<MemoryCategory, string> = {
  preference: "偏好",
  goal: "目标",
  context: "背景",
  relationship: "关系",
};

export const MEMORY_SENSITIVITY_LABELS: Record<MemoryItem["sensitivity"], string> = {
  normal: "普通",
  sensitive: "敏感",
  restricted: "受限",
};

export type ConsentType =
  | "privacy_policy"
  | "terms_of_service"
  | "sensitive_data_processing"
  | "ai_disclaimer"
  | "marketing"
  | "research_reuse"
  | "long_term_memory"
  | "sensitive_memory"
  | "proactive_care";

export type ConsentAction = "grant" | "withdraw";

export type ConsentState = {
  consent_type: ConsentType;
  status: string;
  updated_at: string | null;
};

export const CONSENT_LABELS: Record<ConsentType, string> = {
  privacy_policy: "隐私政策",
  terms_of_service: "服务条款",
  sensitive_data_processing: "敏感数据处理",
  ai_disclaimer: "AI 使用说明",
  marketing: "营销信息",
  research_reuse: "研究复用",
  long_term_memory: "长期记忆",
  sensitive_memory: "敏感记忆",
  proactive_care: "主动关怀",
};

export async function listMemories(
  params: { status?: string; category?: MemoryCategory; q?: string; limit?: number } = {},
): Promise<MemoryItem[]> {
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.category) search.set("category", params.category);
  if (params.q) search.set("q", params.q);
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  const query = search.toString();
  return apiRequest<MemoryItem[]>(`/api/v1/memories${query ? `?${query}` : ""}`);
}

export async function listPendingMemories(): Promise<MemoryItem[]> {
  return apiRequest<MemoryItem[]>("/api/v1/memories/pending");
}

export async function confirmMemory(memoryId: string, expectedVersion: number): Promise<MemoryItem> {
  return apiRequest<MemoryItem>(`/api/v1/memories/${memoryId}/confirm`, {
    method: "POST",
    body: { expected_version: expectedVersion },
  });
}

export async function rejectMemory(
  memoryId: string,
  expectedVersion: number,
  reason?: string,
): Promise<MemoryItem> {
  return apiRequest<MemoryItem>(`/api/v1/memories/${memoryId}/reject`, {
    method: "POST",
    body: { expected_version: expectedVersion, reason: reason ?? null },
  });
}

export async function updateMemory(
  memoryId: string,
  input: { expected_version: number; content?: string; category?: MemoryCategory },
): Promise<MemoryItem> {
  return apiRequest<MemoryItem>(`/api/v1/memories/${memoryId}`, {
    method: "PATCH",
    body: input,
  });
}

export async function deleteMemory(memoryId: string): Promise<void> {
  await apiRequest<void>(`/api/v1/memories/${memoryId}`, { method: "DELETE" });
}

export async function getMemorySettings(): Promise<MemorySettings> {
  return apiRequest<MemorySettings>("/api/v1/memory/settings");
}

export type ExtractionStatus = {
  extraction_enabled: boolean;
  consent_granted: boolean;
  can_extract: boolean;
  reason: string;
  policy_version: string;
  note: string;
};

/** 解释当前为何会/不会产生记忆候选，用于空状态与设置说明。 */
export async function getExtractionStatus(): Promise<ExtractionStatus> {
  return apiRequest<ExtractionStatus>("/api/v1/memory/extraction-status");
}

export async function updateMemorySettings(input: {
  extraction_enabled?: boolean;
  retrieval_enabled?: boolean;
}): Promise<MemorySettings> {
  return apiRequest<MemorySettings>("/api/v1/memory/settings", {
    method: "PATCH",
    body: input,
  });
}

export async function listConsents(): Promise<ConsentState[]> {
  return apiRequest<ConsentState[]>("/api/v1/consents");
}

export async function recordConsent(
  consentType: ConsentType,
  action: ConsentAction,
): Promise<ConsentState> {
  return apiRequest<ConsentState>("/api/v1/consents", {
    method: "POST",
    body: { consent_type: consentType, action },
  });
}
