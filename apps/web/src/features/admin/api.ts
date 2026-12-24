/**
 * 管理后台 API（/api/v1/admin/*）。
 *
 * 与管理端后端契约一一对应：列表/详情为只读，写操作按 SRS §8.3 要求携带二次确认令牌
 * （`X-Confirm-Token`）。令牌绑定「操作 + 资源 + 载荷摘要」，因此签发与消费必须在同一处
 * 固定 payload，避免前端各处拼装导致摘要不一致。
 */

import { createApiClient } from "../../lib/api/client";

const client = createApiClient({
  accessKey: "mindcare.admin_access_token",
  refreshKey: "mindcare.admin_refresh_token",
  refreshPath: "/api/v1/admin/auth/refresh",
});

export function hasAdminSession(): boolean {
  return Boolean(client.getAccessToken());
}

export function clearAdminSession(): void {
  client.clearTokens();
}

// ------------------------------------------------------------------ 类型

export type AdminMe = {
  public_id: string;
  username: string;
  role: string;
  must_change_password: boolean;
  permissions: string[];
};

export type AdminIdentity = {
  identity_type: string;
  identifier: string;
  verified: boolean;
  last_login_at: string | null;
};

export type AdminUserItem = {
  id: string;
  nickname: string | null;
  status: string;
  created_at: string | null;
  last_active_at: string | null;
  identities: AdminIdentity[];
};

export type AdminUserDetail = {
  user: AdminUserItem;
  stats: Record<string, number>;
};

export type AdminAccount = {
  id: string;
  username: string;
  display_name: string;
  role: string;
  status: string;
  must_change_password: boolean;
  last_login_at: string | null;
  created_at: string | null;
};

export type AdminConversation = {
  id: string;
  user_id: string;
  status: string;
  message_count: number;
  last_message_at: string | null;
  created_at: string | null;
};

export type AdminConversationDetail = {
  conversation: AdminConversation;
  safety_summary: Record<string, unknown>;
};

export type AdminAuditLog = {
  id: string;
  actor_type: string;
  actor: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  result: string;
  reason_code: string | null;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  trace_id: string | null;
  created_at: string | null;
};

export type AdminTask = {
  source: string;
  id: string;
  kind: string;
  status: string;
  attempts: number;
  scheduled_at: string | null;
  error_code: string | null;
  created_at: string | null;
};

export type AdminConfigCatalogItem = {
  config_type: string;
  config_key: string;
  active_version: string | null;
  activated_at: string | null;
  version_count: number;
  runtime: Record<string, unknown> | null;
  drift: boolean | null;
};

export type AdminConfigVersion = {
  version: string;
  status: string;
  checksum: string;
  change_summary: string | null;
  activated_at: string | null;
  archived_at: string | null;
  rollback_of_version: string | null;
  created_at: string | null;
};

export type AdminConfigDetail = {
  config_type: string;
  config_key: string;
  active_version: string | null;
  runtime: Record<string, unknown> | null;
  drift: boolean | null;
  versions: AdminConfigVersion[];
};

export type AdminOverview = {
  window_hours: number;
  generated_at: string;
  users: { total: number; active: number; suspended: number };
  admins: { total: number; active: number };
  conversations: { total: number };
  messages_24h: number;
  agent_executions_24h: Record<string, number>;
  safety_events_24h: { total: number; by_risk: Record<string, number>; high_risk: number };
  model_calls_24h: {
    total: number;
    failed: number;
    failure_rate: number;
    avg_latency_ms: number | null;
  };
  notifications_24h: number;
  care_tasks: Record<string, number>;
  outbox: Record<string, number>;
  knowledge_jobs: Record<string, number>;
};

export type AdminRole =
  | "super_admin"
  | "ops"
  | "content_reviewer"
  | "safety_reviewer"
  | "auditor"
  | "readonly";

export const ADMIN_ROLE_OPTIONS: { value: AdminRole; label: string }[] = [
  { value: "super_admin", label: "超级管理员" },
  { value: "ops", label: "运维" },
  { value: "content_reviewer", label: "内容审核" },
  { value: "safety_reviewer", label: "安全审核" },
  { value: "auditor", label: "审计员" },
  { value: "readonly", label: "只读" },
];

// ------------------------------------------------------------------ 鉴权

export async function adminLogin(username: string, password: string): Promise<void> {
  const pair = await client.request<{
    access_token: string;
    refresh_token: string;
  }>("/api/v1/admin/auth/login", {
    method: "POST",
    auth: false,
    body: { username, password },
  });
  client.setTokens(pair.access_token, pair.refresh_token);
}

export async function adminLogout(): Promise<void> {
  const refresh = client.getRefreshToken();
  if (refresh) {
    try {
      await client.request<void>("/api/v1/admin/auth/logout", {
        method: "POST",
        auth: false,
        body: { refresh_token: refresh },
      });
    } catch {
      // 登出失败不阻塞本地清理
    }
  }
  client.clearTokens();
}

export function fetchAdminMe(): Promise<AdminMe> {
  return client.request<AdminMe>("/api/v1/admin/auth/me");
}

// ------------------------------------------------------------------ 二次确认

async function issueConfirmation(input: {
  action: string;
  resourceType: string;
  resourcePublicId?: string | null;
  payload: Record<string, unknown>;
}): Promise<string> {
  const result = await client.request<{ token: string; expires_at: string }>(
    "/api/v1/admin/confirmations",
    {
      method: "POST",
      body: {
        action: input.action,
        resource_type: input.resourceType,
        resource_public_id: input.resourcePublicId ?? null,
        payload: input.payload,
      },
    },
  );
  return result.token;
}

function withConfirm(token: string): { headers: Record<string, string> } {
  return { headers: { "X-Confirm-Token": token } };
}

// ------------------------------------------------------------------ 用户

export function listUsers(params: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
}): Promise<{ items: AdminUserItem[]; total: number }> {
  const query = new URLSearchParams();
  if (params.status) query.set("status", params.status);
  if (params.q) query.set("q", params.q);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));
  const suffix = query.toString();
  return client.request(`/api/v1/admin/users${suffix ? `?${suffix}` : ""}`);
}

export function getUser(publicId: string): Promise<AdminUserDetail> {
  return client.request<AdminUserDetail>(`/api/v1/admin/users/${publicId}`);
}

export async function disableUser(publicId: string): Promise<AdminUserItem> {
  const token = await issueConfirmation({
    action: "user.disable",
    resourceType: "user",
    resourcePublicId: publicId,
    payload: { user_id: publicId },
  });
  return client.request<AdminUserItem>(`/api/v1/admin/users/${publicId}/disable`, {
    method: "POST",
    ...withConfirm(token),
  });
}

export function enableUser(publicId: string): Promise<AdminUserItem> {
  return client.request<AdminUserItem>(`/api/v1/admin/users/${publicId}/enable`, {
    method: "POST",
  });
}

// ------------------------------------------------------------------ 后台账号

export function listAdmins(): Promise<{ items: AdminAccount[] }> {
  return client.request("/api/v1/admin/admins");
}

export async function createAdmin(input: {
  username: string;
  display_name: string;
  role: AdminRole;
  password: string;
}): Promise<AdminAccount> {
  const token = await issueConfirmation({
    action: "admin.create",
    resourceType: "admin_user",
    payload: { username: input.username, role: input.role },
  });
  return client.request<AdminAccount>("/api/v1/admin/admins", {
    method: "POST",
    body: input,
    ...withConfirm(token),
  });
}

export async function updateAdminRole(publicId: string, role: AdminRole): Promise<AdminAccount> {
  const token = await issueConfirmation({
    action: "admin.role_change",
    resourceType: "admin_user",
    resourcePublicId: publicId,
    payload: { role },
  });
  return client.request<AdminAccount>(`/api/v1/admin/admins/${publicId}`, {
    method: "PATCH",
    body: { role },
    ...withConfirm(token),
  });
}

export async function disableAdmin(publicId: string): Promise<AdminAccount> {
  const token = await issueConfirmation({
    action: "admin.disable",
    resourceType: "admin_user",
    resourcePublicId: publicId,
    payload: { admin_id: publicId },
  });
  return client.request<AdminAccount>(`/api/v1/admin/admins/${publicId}/disable`, {
    method: "POST",
    ...withConfirm(token),
  });
}

export function enableAdmin(publicId: string): Promise<AdminAccount> {
  return client.request<AdminAccount>(`/api/v1/admin/admins/${publicId}/enable`, {
    method: "POST",
  });
}

// ------------------------------------------------------------------ 会话巡检

export function listConversations(params: {
  limit?: number;
  offset?: number;
}): Promise<{ items: AdminConversation[]; total: number }> {
  const query = new URLSearchParams();
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));
  const suffix = query.toString();
  return client.request(`/api/v1/admin/conversations${suffix ? `?${suffix}` : ""}`);
}

export function getConversation(publicId: string): Promise<AdminConversationDetail> {
  return client.request<AdminConversationDetail>(`/api/v1/admin/conversations/${publicId}`);
}

// ------------------------------------------------------------------ 审计与任务

export function listAuditLogs(params: {
  action?: string;
  resourceType?: string;
  result?: string;
  actor?: string;
  limit?: number;
  offset?: number;
}): Promise<{ items: AdminAuditLog[]; total: number }> {
  const query = new URLSearchParams();
  if (params.action) query.set("action", params.action);
  if (params.resourceType) query.set("resource_type", params.resourceType);
  if (params.result) query.set("result", params.result);
  if (params.actor) query.set("actor", params.actor);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));
  const suffix = query.toString();
  return client.request(`/api/v1/admin/audit-logs${suffix ? `?${suffix}` : ""}`);
}

export function listTasks(params: {
  source?: string;
  status?: string;
  limit?: number;
}): Promise<{ items: AdminTask[] }> {
  const query = new URLSearchParams();
  if (params.source) query.set("source", params.source);
  if (params.status) query.set("status", params.status);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  const suffix = query.toString();
  return client.request(`/api/v1/admin/tasks${suffix ? `?${suffix}` : ""}`);
}

export function fetchOverview(): Promise<AdminOverview> {
  return client.request<AdminOverview>("/api/v1/admin/monitoring/overview");
}

// ------------------------------------------------------------------ 配置版本

export function listConfigs(): Promise<{ items: AdminConfigCatalogItem[] }> {
  return client.request("/api/v1/admin/configs");
}

export function getConfig(configType: string, configKey: string): Promise<AdminConfigDetail> {
  return client.request(`/api/v1/admin/configs/${configType}/${encodeURIComponent(configKey)}`);
}

export async function activateConfig(
  configType: string,
  configKey: string,
  version: string,
): Promise<AdminConfigVersion> {
  const token = await issueConfirmation({
    action: "config.activate",
    resourceType: "config",
    resourcePublicId: `${configType}:${configKey}`,
    payload: { version },
  });
  return client.request<AdminConfigVersion>(
    `/api/v1/admin/configs/${configType}/${encodeURIComponent(configKey)}/versions/${version}/activate`,
    { method: "POST", ...withConfirm(token) },
  );
}

export async function rollbackConfig(
  configType: string,
  configKey: string,
  targetVersion?: string,
): Promise<AdminConfigVersion> {
  const token = await issueConfirmation({
    action: "config.rollback",
    resourceType: "config",
    resourcePublicId: `${configType}:${configKey}`,
    payload: targetVersion ? { target_version: targetVersion } : {},
  });
  return client.request<AdminConfigVersion>(
    `/api/v1/admin/configs/${configType}/${encodeURIComponent(configKey)}/rollback`,
    {
      method: "POST",
      body: { target_version: targetVersion ?? null },
      ...withConfirm(token),
    },
  );
}
