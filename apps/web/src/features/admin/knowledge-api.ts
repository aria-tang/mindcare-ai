/**
 * 管理端知识库 API（/api/v1/admin/knowledge/*）。
 *
 * 与后端 router 逐字段对应；文档状态与审核状态枚举来自 knowledge/domain/enums.py。
 */

import { createApiClient } from "../../lib/api/client";

const client = createApiClient({
  accessKey: "mindcare.admin_access_token",
  refreshKey: "mindcare.admin_refresh_token",
  refreshPath: "/api/v1/admin/auth/refresh",
});

const BASE = "/api/v1/admin/knowledge";

export type KnowledgeBase = {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  status: string;
  created_at: string | null;
};

export type KnowledgeDocument = {
  id: string;
  knowledge_base_id: string;
  title: string;
  status: string;
  review_status: string;
  source_title: string | null;
  source_publisher: string | null;
  source_url: string | null;
  source_published_on: string | null;
  applicable_scope: string | null;
  copyright_note: string | null;
  reviewed_at: string | null;
  current_version: string | null;
  published_version: string | null;
  chunk_count: number;
  error_code: string | null;
  updated_at: string | null;
};

export type KnowledgeVersion = {
  id: string;
  version: string;
  status: string;
  index_status: string;
  page_count: number | null;
  chunk_count: number | null;
  error_code: string | null;
  published_at: string | null;
  created_at: string | null;
};

export type IngestionJob = {
  id: string;
  version_id: string;
  status: string;
  stage: string;
  attempt: number;
  error_code: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type KnowledgeDocumentDetail = {
  document: KnowledgeDocument;
  versions: KnowledgeVersion[];
  jobs: IngestionJob[];
};

export type RetrievalRun = {
  id: string;
  query_hash: string;
  query_length: number;
  top_k: number;
  candidate_count: number;
  result_count: number;
  quality: string;
  quality_reason: string | null;
  embedding_model: string | null;
  rerank_model: string | null;
  latency_ms: number | null;
  created_at: string | null;
};

export type KnowledgeEvaluation = {
  id: string;
  dataset_name: string;
  dataset_version: string;
  k: number;
  sample_count: number;
  recall_at_k: number;
  mrr: number;
  ndcg_at_k: number;
  human_relevance_rate: number | null;
  embedding_model: string | null;
  rerank_model: string | null;
  created_at: string | null;
};

export type ReconcileResult = {
  checked_documents: number;
  checked_versions: number;
  reindex_enqueued: number;
  deleted_chunks: number;
  note: string | null;
};

function query(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  });
  const text = search.toString();
  return text ? `?${text}` : "";
}

export async function listKnowledgeBases(): Promise<KnowledgeBase[]> {
  const data = await client.request<{ items: KnowledgeBase[] }>(`${BASE}/bases`);
  return data.items;
}

export async function createKnowledgeBase(payload: {
  name: string;
  description?: string | null;
}): Promise<KnowledgeBase> {
  return client.request<KnowledgeBase>(`${BASE}/bases`, { method: "POST", body: payload });
}

export async function listKnowledgeDocuments(params: {
  knowledgeBaseId?: string;
  status?: string;
  q?: string;
  limit?: number;
}): Promise<KnowledgeDocument[]> {
  const data = await client.request<{ items: KnowledgeDocument[] }>(
    `${BASE}/documents${query({
      knowledge_base_id: params.knowledgeBaseId,
      status: params.status,
      q: params.q,
      limit: params.limit ?? 50,
    })}`,
  );
  return data.items;
}

export async function getKnowledgeDocument(id: string): Promise<KnowledgeDocumentDetail> {
  return client.request<KnowledgeDocumentDetail>(`${BASE}/documents/${id}`);
}

export async function reviewKnowledgeDocument(
  id: string,
  approved: boolean,
  comment?: string,
): Promise<KnowledgeDocument> {
  return client.request<KnowledgeDocument>(`${BASE}/documents/${id}/review`, {
    method: "POST",
    body: { approved, comment: comment ?? null },
  });
}

export async function deleteKnowledgeDocument(id: string): Promise<void> {
  await client.request<void>(`${BASE}/documents/${id}`, { method: "DELETE" });
}

export async function archiveKnowledgeDocument(id: string): Promise<KnowledgeDocument> {
  return client.request<KnowledgeDocument>(`${BASE}/documents/${id}/archive`, { method: "POST" });
}

export async function restoreKnowledgeDocument(id: string): Promise<KnowledgeDocument> {
  return client.request<KnowledgeDocument>(`${BASE}/documents/${id}/restore`, { method: "POST" });
}

export async function reindexKnowledgeDocument(id: string): Promise<{ enqueued: number }> {
  return client.request<{ enqueued: number }>(`${BASE}/documents/${id}/reindex`, {
    method: "POST",
  });
}

export async function rebuildKnowledgeIndex(payload: {
  knowledgeBaseId?: string;
  dropIndex?: boolean;
}): Promise<{ enqueued: number }> {
  return client.request<{ enqueued: number }>(`${BASE}/index/rebuild`, {
    method: "POST",
    body: {
      knowledge_base_id: payload.knowledgeBaseId ?? null,
      drop_index: payload.dropIndex ?? false,
    },
  });
}

export async function reconcileKnowledgeIndex(): Promise<ReconcileResult> {
  return client.request<ReconcileResult>(`${BASE}/index/reconcile`, { method: "POST" });
}

export async function listRetrievalRuns(limit = 20): Promise<RetrievalRun[]> {
  const data = await client.request<{ items: RetrievalRun[] }>(
    `${BASE}/retrieval-runs${query({ limit })}`,
  );
  return data.items;
}

export async function listEvaluations(limit = 10): Promise<KnowledgeEvaluation[]> {
  const data = await client.request<{ items: KnowledgeEvaluation[] }>(
    `${BASE}/evaluations${query({ limit })}`,
  );
  return data.items;
}
