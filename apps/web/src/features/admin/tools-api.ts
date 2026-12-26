/**
 * 管理端工具库 API（/api/v1/admin/tools/*）。
 *
 * 发布与停用必须由后端状态机推进：前端只调用对应接口，不直接改工具状态。
 */

import { createApiClient } from "../../lib/api/client";

const client = createApiClient({
  accessKey: "mindcare.admin_access_token",
  refreshKey: "mindcare.admin_refresh_token",
  refreshPath: "/api/v1/admin/auth/refresh",
});

const BASE = "/api/v1/admin/tools";

export type ToolCategory = {
  id: string;
  code: string;
  name: string;
  description: string | null;
  sort_order: number;
  status: string;
};

export type AdminTool = {
  id: string;
  category_id: string;
  category_code: string;
  code: string;
  name: string;
  summary: string | null;
  description: string | null;
  goal: string | null;
  risk_level: string;
  evidence_level: string | null;
  difficulty: string | null;
  applicable_conditions: string[] | null;
  contraindications: Record<string, unknown> | null;
  estimated_duration_minutes: number | null;
  tags: string[] | null;
  status: string;
  current_version: string | null;
  current_version_review_status: string | null;
};

export type ToolVersion = {
  id: string;
  version: string;
  review_status: string;
  published_at: string | null;
  content: Record<string, unknown> | null;
  safety_notes: string[] | null;
  evidence_sources: string[] | null;
};

export type ToolDetail = { tool: AdminTool; versions: ToolVersion[] };

export type ToolExecution = {
  id: string;
  tool_name: string;
  tool_version: string;
  risk_level: string;
  status: string;
  approval_required: boolean;
  error_code: string | null;
  latency_ms: number | null;
  created_at: string | null;
};

export type ToolApproval = {
  id: string;
  execution_id: string;
  status: string;
  requested_at: string | null;
  expires_at: string | null;
};

export type ToolFeedbackSummary = {
  total_feedback: number;
  actions: Record<string, number>;
  top_rejection_reasons: [string, number][];
  acceptance_rate_by_tool: Record<string, number>;
  note: string;
};

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== "") search.set(key, String(value));
  });
  const text = search.toString();
  return text ? `?${text}` : "";
}

export async function listToolCategories(): Promise<ToolCategory[]> {
  const data = await client.request<{ items: ToolCategory[] }>(`${BASE}/categories`);
  return data.items;
}

export async function createToolCategory(payload: {
  code: string;
  name: string;
  description?: string | null;
  sort_order?: number;
}): Promise<ToolCategory> {
  return client.request<ToolCategory>(`${BASE}/categories`, { method: "POST", body: payload });
}

export async function listAdminTools(params: {
  status?: string;
  categoryId?: string;
  riskLevel?: string;
  q?: string;
  limit?: number;
}): Promise<AdminTool[]> {
  const data = await client.request<{ items: AdminTool[] }>(
    `${BASE}${query({
      status: params.status,
      category_id: params.categoryId,
      risk_level: params.riskLevel,
      q: params.q,
      limit: params.limit ?? 50,
    })}`,
  );
  return data.items;
}

export async function getAdminTool(id: string): Promise<ToolDetail> {
  return client.request<ToolDetail>(`${BASE}/${id}`);
}

export async function createTool(payload: {
  category_id: string;
  code: string;
  name: string;
  summary?: string | null;
  goal?: string | null;
  risk_level?: string;
  estimated_duration_minutes?: number | null;
  tags?: string[] | null;
}): Promise<AdminTool> {
  return client.request<AdminTool>(BASE, { method: "POST", body: payload });
}

export async function createToolVersion(
  toolId: string,
  payload: {
    content?: Record<string, unknown> | null;
    safety_notes?: string[] | null;
    evidence_sources?: string[] | null;
  },
): Promise<ToolVersion> {
  return client.request<ToolVersion>(`${BASE}/${toolId}/versions`, {
    method: "POST",
    body: payload,
  });
}

export async function submitToolVersion(toolId: string, versionId: string): Promise<ToolVersion> {
  return client.request<ToolVersion>(`${BASE}/${toolId}/versions/${versionId}/submit`, {
    method: "POST",
  });
}

export async function reviewToolVersion(
  toolId: string,
  versionId: string,
  approved: boolean,
  comment?: string,
): Promise<ToolVersion> {
  return client.request<ToolVersion>(`${BASE}/${toolId}/versions/${versionId}/review`, {
    method: "POST",
    body: { approved, comment: comment ?? null },
  });
}

export async function setCurrentToolVersion(toolId: string, versionId: string): Promise<AdminTool> {
  return client.request<AdminTool>(`${BASE}/${toolId}/versions/${versionId}/current`, {
    method: "POST",
  });
}

export async function publishTool(toolId: string): Promise<AdminTool> {
  return client.request<AdminTool>(`${BASE}/${toolId}/publish`, { method: "POST" });
}

export async function disableTool(toolId: string): Promise<AdminTool> {
  return client.request<AdminTool>(`${BASE}/${toolId}/disable`, { method: "POST" });
}

export async function listToolExecutions(params: {
  status?: string;
  toolName?: string;
  limit?: number;
}): Promise<ToolExecution[]> {
  const data = await client.request<{ items: ToolExecution[] }>(
    `${BASE}/executions${query({
      status: params.status,
      tool_name: params.toolName,
      limit: params.limit ?? 50,
    })}`,
  );
  return data.items;
}

export async function listToolApprovals(): Promise<ToolApproval[]> {
  const data = await client.request<{ items: ToolApproval[] }>(`${BASE}/approvals`);
  return data.items;
}

export async function decideToolApproval(
  approvalId: string,
  approved: boolean,
  note?: string,
): Promise<ToolApproval> {
  return client.request<ToolApproval>(`${BASE}/approvals/${approvalId}/decision`, {
    method: "POST",
    body: { approved, note: note ?? null },
  });
}

export async function fetchToolFeedback(): Promise<ToolFeedbackSummary> {
  return client.request<ToolFeedbackSummary>(`${BASE}/analysis/feedback`);
}
