/** 主动关怀 API（/api/v1/care）。 */

import { apiRequest } from "../../lib/api/client";

export type CarePreferences = {
  enabled: boolean;
  timezone: string;
  quiet_hours_start: string | null;
  quiet_hours_end: string | null;
  daily_limit: number;
  weekly_limit: number;
  min_interval_hours: number;
  version: number;
  policy_version: string;
  note: string;
};

export type CareOverview = {
  consent: { consent_type: string; status: string };
  preferences: Omit<CarePreferences, "version" | "policy_version" | "note">;
  plans: { total: number; active: number; paused: number };
  next_scheduled_at: string | null;
  unread_notifications: number;
  policy_version: string;
  note: string;
};

export type CarePlan = {
  id: string;
  name: string;
  trigger_type: "scheduled" | "contextual";
  schedule: Record<string, unknown>;
  context: Record<string, unknown>;
  status: "active" | "paused" | "cancelled";
  timezone: string;
  version: number;
  paused_at: string | null;
  cancelled_at: string | null;
  created_at: string | null;
};

export type CareTask = {
  id: string;
  status: "scheduled" | "running" | "sent" | "suppressed" | "cancelled" | "failed";
  source: string;
  scheduled_at: string | null;
  timezone: string;
  attempt_count: number;
  suppression_reason: string | null;
  last_error_code: string | null;
  completed_at: string | null;
};

export type CareInteraction = {
  id: string;
  interaction_type: string;
  reason_code: string | null;
  detail: Record<string, unknown> | null;
  occurred_at: string | null;
};

export const PLAN_STATUS_LABELS: Record<CarePlan["status"], string> = {
  active: "启用中",
  paused: "已暂停",
  cancelled: "已取消",
};

export async function getOverview(): Promise<CareOverview> {
  return apiRequest<CareOverview>("/api/v1/care/overview");
}

export async function getPreferences(): Promise<CarePreferences> {
  return apiRequest<CarePreferences>("/api/v1/care/preferences");
}

export async function updatePreferences(
  input: Partial<
    Pick<
      CarePreferences,
      | "enabled"
      | "timezone"
      | "quiet_hours_start"
      | "quiet_hours_end"
      | "daily_limit"
      | "weekly_limit"
      | "min_interval_hours"
    >
  >,
): Promise<CarePreferences> {
  return apiRequest<CarePreferences>("/api/v1/care/preferences", {
    method: "PATCH",
    body: input,
  });
}

export async function listPlans(): Promise<CarePlan[]> {
  const body = await apiRequest<{ items: CarePlan[]; total: number }>("/api/v1/care/plans");
  return body.items;
}

export async function createPlan(input: {
  name: string;
  trigger_type: "scheduled" | "contextual";
  times?: string[];
  weekdays?: number[];
  event?: string | null;
  cooldown_hours?: number | null;
  timezone?: string | null;
}): Promise<CarePlan> {
  return apiRequest<CarePlan>("/api/v1/care/plans", { method: "POST", body: input });
}

export async function setPlanState(
  planId: string,
  action: "pause" | "resume" | "cancel",
): Promise<CarePlan> {
  return apiRequest<CarePlan>(`/api/v1/care/plans/${planId}/${action}`, { method: "POST" });
}

export async function listTasks(limit = 10): Promise<CareTask[]> {
  const body = await apiRequest<{ items: CareTask[]; total: number }>(
    `/api/v1/care/tasks?limit=${limit}`,
  );
  return body.items;
}

export async function listInteractions(limit = 10): Promise<CareInteraction[]> {
  const body = await apiRequest<{ items: CareInteraction[]; total: number }>(
    `/api/v1/care/interactions?limit=${limit}`,
  );
  return body.items;
}

export async function submitTaskFeedback(
  taskId: string,
  action: "helpful" | "dismiss" | "snooze" | "unsubscribe",
): Promise<void> {
  await apiRequest(`/api/v1/care/tasks/${taskId}/feedback`, {
    method: "POST",
    body: { action },
  });
}

export type Notification = {
  id: string;
  type: "care_reminder" | "care_safety_support" | "system";
  title: string;
  body: string;
  payload: Record<string, unknown> | null;
  status: "unread" | "read";
  source_type: string | null;
  read_at: string | null;
  created_at: string | null;
  expires_at: string | null;
};

export const NOTIFICATION_TYPE_LABELS: Record<Notification["type"], string> = {
  care_reminder: "关怀提醒",
  care_safety_support: "支持提示",
  system: "系统通知",
};

export async function listNotifications(
  params: { unreadOnly?: boolean; limit?: number; offset?: number } = {},
): Promise<{ items: Notification[]; total: number; has_more: boolean }> {
  const search = new URLSearchParams();
  if (params.unreadOnly) search.set("unread_only", "true");
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  if (params.offset !== undefined) search.set("offset", String(params.offset));
  const query = search.toString();
  return apiRequest(`/api/v1/notifications${query ? `?${query}` : ""}`);
}

export async function getUnreadCount(): Promise<number> {
  const body = await apiRequest<{ unread: number }>("/api/v1/notifications/unread-count");
  return body.unread;
}

export async function markNotificationRead(notificationId: string): Promise<void> {
  await apiRequest(`/api/v1/notifications/${notificationId}/read`, { method: "POST" });
}

export async function markAllNotificationsRead(): Promise<number> {
  const body = await apiRequest<{ updated: number }>("/api/v1/notifications/read-all", {
    method: "POST",
  });
  return body.updated;
}
