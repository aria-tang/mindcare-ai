/** 成长目标 API（Phase 3 后端契约：/api/v1/growth）。 */

import { apiRequest } from "../../lib/api/client";

export type GoalStatus = "draft" | "active" | "paused" | "completed" | "abandoned";
export type ActionStatus = "pending" | "in_progress" | "completed" | "skipped";

export type GrowthGoal = {
  id: string;
  title: string;
  description: string | null;
  status: GoalStatus;
  progress_percent: number;
  target_date: string | null;
  source_type: "conversation" | "manual";
  source_conversation_id: string | null;
  confirmed_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  version: number;
  created_at: string | null;
  updated_at: string | null;
};

export type GrowthGoalList = { items: GrowthGoal[]; total: number; note: string };

export type GrowthAction = {
  id: string;
  title: string;
  description: string | null;
  tool_id: string | null;
  tool_name: string | null;
  tool_version: string | null;
  order_index: number;
  status: ActionStatus;
  completed_at: string | null;
  practice_session_id: string | null;
};

export type GrowthEvent = {
  id: string;
  event_type: string;
  actor_type: string;
  reason: string | null;
  created_at: string | null;
};

export type GrowthGoalDetail = {
  goal: GrowthGoal;
  actions: GrowthAction[];
  events: GrowthEvent[];
  note: string;
};

export type GrowthSuggestion = {
  recommendation_id: string;
  tool_id: string;
  tool_name: string | null;
  tool_version: string | null;
  reason_codes: string[];
  reason_text: string | null;
  estimated_duration_minutes: number | null;
};

export type GrowthSuggestionList = {
  goal_id: string;
  items: GrowthSuggestion[];
  note: string;
};

export type GrowthPolicy = {
  policy_version: string;
  progress_note: string;
  candidate_note: string;
};

export const GOAL_STATUS_LABELS: Record<GoalStatus, string> = {
  draft: "待确认",
  active: "进行中",
  paused: "已暂停",
  completed: "已完成",
  abandoned: "已放弃",
};

export const ACTION_STATUS_LABELS: Record<ActionStatus, string> = {
  pending: "待开始",
  in_progress: "进行中",
  completed: "已完成",
  skipped: "已跳过",
};

export async function getPolicy(): Promise<GrowthPolicy> {
  return apiRequest<GrowthPolicy>("/api/v1/growth/policy");
}

export async function listGoals(
  params: { status?: GoalStatus; limit?: number } = {},
): Promise<GrowthGoalList> {
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  const query = search.toString();
  return apiRequest<GrowthGoalList>(`/api/v1/growth/goals${query ? `?${query}` : ""}`);
}

export async function listCandidates(limit = 20): Promise<GrowthGoalList> {
  return apiRequest<GrowthGoalList>(`/api/v1/growth/goals/candidates?limit=${limit}`);
}

/** 创建目标必须携带 confirmed；对话产生的目标先落 draft，再由此确认。 */
export async function createGoal(input: {
  title: string;
  description?: string | null;
  target_date?: string | null;
}): Promise<GrowthGoal> {
  return apiRequest<GrowthGoal>("/api/v1/growth/goals", {
    method: "POST",
    body: { ...input, idempotency_key: crypto.randomUUID(), confirmed: true },
  });
}

export async function getGoal(goalId: string): Promise<GrowthGoalDetail> {
  return apiRequest<GrowthGoalDetail>(`/api/v1/growth/goals/${goalId}`);
}

export async function confirmGoal(goalId: string, expectedVersion?: number): Promise<GrowthGoal> {
  return apiRequest<GrowthGoal>(`/api/v1/growth/goals/${goalId}/confirm`, {
    method: "POST",
    body: { expected_version: expectedVersion ?? null },
  });
}

export async function changeGoalStatus(
  goalId: string,
  status: GoalStatus,
  expectedVersion?: number,
  reason?: string,
): Promise<GrowthGoal> {
  return apiRequest<GrowthGoal>(`/api/v1/growth/goals/${goalId}/status`, {
    method: "POST",
    body: { status, expected_version: expectedVersion ?? null, reason: reason ?? null },
  });
}

export async function updateGoal(
  goalId: string,
  input: { title?: string; description?: string | null; target_date?: string | null },
  expectedVersion?: number,
): Promise<GrowthGoal> {
  return apiRequest<GrowthGoal>(`/api/v1/growth/goals/${goalId}`, {
    method: "PATCH",
    body: { ...input, expected_version: expectedVersion ?? null },
  });
}

export async function addAction(
  goalId: string,
  input: {
    title: string;
    description?: string | null;
    tool_id?: string | null;
    order_index?: number | null;
  },
): Promise<GrowthAction> {
  return apiRequest<GrowthAction>(`/api/v1/growth/goals/${goalId}/actions`, {
    method: "POST",
    body: input,
  });
}

/** 编辑未完成行动项：改标题 / 描述，或用 order_index 调整位置。 */
export async function updateAction(
  goalId: string,
  actionId: string,
  input: { title?: string; description?: string | null; order_index?: number },
): Promise<GrowthAction> {
  return apiRequest<GrowthAction>(`/api/v1/growth/goals/${goalId}/actions/${actionId}`, {
    method: "PATCH",
    body: input,
  });
}

/** 删除未完成的行动项；服务端会重算并保留可用进度。 */
export async function deleteAction(goalId: string, actionId: string): Promise<void> {
  return apiRequest<void>(`/api/v1/growth/goals/${goalId}/actions/${actionId}`, {
    method: "DELETE",
  });
}

export async function setActionStatus(
  goalId: string,
  actionId: string,
  status: ActionStatus,
  practiceSessionId?: string | null,
): Promise<GrowthAction> {
  return apiRequest<GrowthAction>(`/api/v1/growth/goals/${goalId}/actions/${actionId}`, {
    method: "PATCH",
    body: { status, practice_session_id: practiceSessionId ?? null },
  });
}

export async function listSuggestions(goalId: string, limit = 3): Promise<GrowthSuggestionList> {
  return apiRequest<GrowthSuggestionList>(
    `/api/v1/growth/goals/${goalId}/suggestions?limit=${limit}`,
  );
}
