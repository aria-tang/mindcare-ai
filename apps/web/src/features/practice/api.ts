/** 自助练习 API：工具库（/practice-tools）与会话（/practice/sessions）。 */

import { apiRequest } from "../../lib/api/client";

export type ToolCategory = {
  id: string;
  code: string;
  name: string;
  description: string | null;
  sort_order: number;
  status: string;
};

export type Tool = {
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

/** 步骤补充信息：与 `content.steps` 按下标对应，可缺省。 */
export type ToolStepDetail = {
  duration_seconds?: number | null;
  tip?: string | null;
  [key: string]: unknown;
};

export type ToolVersion = {
  id: string;
  version: string;
  review_status: string;
  published_at: string | null;
  content: {
    steps?: string[];
    step_details?: (ToolStepDetail | null)[] | null;
    [key: string]: unknown;
  } | null;
  safety_notes: string[] | null;
  evidence_sources: string[] | null;
};

export type ToolDetail = { tool: Tool; versions: ToolVersion[] };

export type SessionStatus =
  | "pending"
  | "in_progress"
  | "paused"
  | "completed"
  | "skipped"
  | "abandoned";

export type PracticeSession = {
  id: string;
  tool_id: string;
  tool_code: string | null;
  tool_name: string | null;
  tool_version: string | null;
  status: SessionStatus;
  started_at: string | null;
  ended_at: string | null;
  duration_seconds: number | null;
  completion_percent: number;
  version: number;
  created_at: string | null;
  updated_at: string | null;
};

export type PracticeFeedback = {
  session_id: string;
  usefulness_score: number | null;
  difficulty_score: number | null;
  mood_before: number | null;
  mood_after: number | null;
  feedback_text: string | null;
  would_repeat: boolean | null;
  note: string;
};

export type PracticeSessionDetail = {
  session: PracticeSession;
  events: PracticeStepEvent[];
  feedback: PracticeFeedback | null;
};

/** 步骤事件：进度只由服务端按 STEP_COMPLETED 事件计算。 */
export type PracticeStepEventType = "STEP_STARTED" | "STEP_COMPLETED";

export type PracticeStepEvent = {
  id: string;
  event_type: string;
  event_key: string;
  occurred_at: string | null;
  payload: Record<string, unknown> | null;
};

export type StepEventInput = {
  event_type: PracticeStepEventType;
  /** 步骤身份（`s1` 起），与 `content.steps` 下标对应。 */
  step_id?: string | null;
  step_index?: number | null;
  /** 幂等键，每次上报生成新的唯一值。 */
  event_key?: string | null;
  payload?: Record<string, unknown> | null;
};

export type PracticeSessionList = { items: PracticeSession[]; total: number };

export type PracticeStats = {
  period: Record<string, unknown>;
  sample_size: number;
  tools: Record<string, unknown>[];
  note: string;
};

export const SESSION_STATUS_LABELS: Record<SessionStatus, string> = {
  pending: "待开始",
  in_progress: "进行中",
  paused: "已暂停",
  completed: "已完成",
  skipped: "已跳过",
  abandoned: "已放弃",
};

export type FeedbackInput = {
  usefulness_score?: number | null;
  difficulty_score?: number | null;
  mood_before?: number | null;
  mood_after?: number | null;
  feedback_text?: string | null;
  would_repeat?: boolean | null;
};

export async function listCategories(): Promise<ToolCategory[]> {
  const body = await apiRequest<{ items: ToolCategory[] }>("/api/v1/practice-tools/categories");
  return body.items;
}

export async function listTools(
  params: { category?: string; q?: string; limit?: number } = {},
): Promise<Tool[]> {
  const search = new URLSearchParams();
  if (params.category) search.set("category", params.category);
  if (params.q) search.set("q", params.q);
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  const query = search.toString();
  const body = await apiRequest<{ items: Tool[] }>(
    `/api/v1/practice-tools${query ? `?${query}` : ""}`,
  );
  return body.items;
}

export async function getTool(toolId: string): Promise<ToolDetail> {
  return apiRequest<ToolDetail>(`/api/v1/practice-tools/${toolId}`);
}

/** 开始练习前必须由用户确认（confirmed: true）。 */
export async function createSession(input: {
  tool_id: string;
  tool_version_id?: string | null;
  recommendation_id?: string | null;
}): Promise<PracticeSession> {
  return apiRequest<PracticeSession>("/api/v1/practice/sessions", {
    method: "POST",
    body: { ...input, confirmed: true },
  });
}

export async function listSessions(
  params: { status?: SessionStatus; limit?: number } = {},
): Promise<PracticeSessionList> {
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  const query = search.toString();
  return apiRequest<PracticeSessionList>(
    `/api/v1/practice/sessions${query ? `?${query}` : ""}`,
  );
}

export async function getSession(sessionId: string): Promise<PracticeSessionDetail> {
  return apiRequest<PracticeSessionDetail>(`/api/v1/practice/sessions/${sessionId}`);
}

export type SessionAction = "start" | "pause" | "resume" | "complete" | "skip" | "abandon";

export async function applySessionAction(
  sessionId: string,
  action: SessionAction,
  completionPercent?: number,
): Promise<PracticeSession> {
  return apiRequest<PracticeSession>(`/api/v1/practice/sessions/${sessionId}/${action}`, {
    method: "POST",
    body:
      completionPercent === undefined
        ? {}
        : { completion_percent: completionPercent },
  });
}

/** 上报步骤事件（STEP_STARTED / STEP_COMPLETED），返回服务端事件对象。 */
export async function recordStep(
  sessionId: string,
  input: StepEventInput,
): Promise<PracticeStepEvent> {
  return apiRequest<PracticeStepEvent>(`/api/v1/practice/sessions/${sessionId}/steps`, {
    method: "POST",
    body: input,
  });
}

export async function submitFeedback(
  sessionId: string,
  input: FeedbackInput,
): Promise<PracticeFeedback> {
  return apiRequest<PracticeFeedback>(`/api/v1/practice/sessions/${sessionId}/feedback`, {
    method: "POST",
    body: input,
  });
}

export async function getStats(): Promise<PracticeStats> {
  return apiRequest<PracticeStats>("/api/v1/practice/sessions/stats");
}
