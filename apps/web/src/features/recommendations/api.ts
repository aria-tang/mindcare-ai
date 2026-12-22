/** 工具推荐 API（/api/v1/recommendations，只接受服务端推荐结果）。 */

import { apiRequest } from "../../lib/api/client";

export type Recommendation = {
  id: string;
  tool_id: string;
  tool_code: string;
  tool_name: string;
  tool_version: string;
  risk_level: string;
  reason_codes: string[];
  reason_text: string | null;
  strategy_version: string;
  rank_score: number | null;
  status: string;
  expires_at: string | null;
  created_at: string | null;
};

export type RecommendationSurface = "home" | "explore";

export async function listRecommendations(
  params: { surface?: RecommendationSurface; limit?: number; query?: string } = {},
): Promise<Recommendation[]> {
  const search = new URLSearchParams();
  if (params.surface) search.set("surface", params.surface);
  if (params.limit !== undefined) search.set("limit", String(params.limit));
  if (params.query) search.set("query", params.query);
  const query = search.toString();
  const body = await apiRequest<{ items: Recommendation[]; exclusions: string[] }>(
    `/api/v1/recommendations${query ? `?${query}` : ""}`,
  );
  return body.items;
}

export async function submitRecommendationFeedback(
  recommendationId: string,
  action: "accept" | "ignore" | "defer" | "reject",
  reasonCode?: string,
): Promise<Recommendation> {
  return apiRequest<Recommendation>(`/api/v1/recommendations/${recommendationId}/feedback`, {
    method: "POST",
    body: { action, reason_code: reasonCode ?? null },
  });
}
