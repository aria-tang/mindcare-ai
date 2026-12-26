/** 知识库管理：文档生命周期、审核、索引维护与检索质量。 */

import { useState } from "react";

import {
  archiveKnowledgeDocument,
  createKnowledgeBase,
  deleteKnowledgeDocument,
  getKnowledgeDocument,
  listEvaluations,
  listKnowledgeBases,
  listKnowledgeDocuments,
  listRetrievalRuns,
  rebuildKnowledgeIndex,
  reconcileKnowledgeIndex,
  reindexKnowledgeDocument,
  restoreKnowledgeDocument,
  reviewKnowledgeDocument,
  type KnowledgeDocument,
  type KnowledgeDocumentDetail,
} from "../../features/admin/knowledge-api";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  FormField,
  LoadingState,
  Notice,
  PageHeader,
  SectionCard,
  StatusPill,
  dangerButton,
  inputClass,
  primaryButton,
  secondaryButton,
  subtleButton,
  tableCell,
  tableHeadCell,
} from "../../components/states";
import { formatDateTime } from "../../lib/format";
import { normalizeError } from "../../lib/errors";

const DOC_STATUS: { value: string; label: string; tone: "muted" | "brand" | "warn" | "danger" }[] = [
  { value: "draft", label: "草稿", tone: "muted" },
  { value: "ingesting", label: "解析中", tone: "warn" },
  { value: "active", label: "已发布", tone: "brand" },
  { value: "failed", label: "异常", tone: "danger" },
  { value: "archived", label: "已归档", tone: "muted" },
];

const REVIEW_STATUS: Record<string, { label: string; tone: "muted" | "brand" | "warn" | "danger" }> = {
  pending: { label: "待审核", tone: "warn" },
  approved: { label: "审核通过", tone: "brand" },
  rejected: { label: "审核拒绝", tone: "danger" },
};

function docStatusMeta(status: string) {
  return DOC_STATUS.find((item) => item.value === status) ?? { value: status, label: status, tone: "muted" as const };
}

export function AdminKnowledgePage() {
  const [baseId, setBaseId] = useState("");
  const [status, setStatus] = useState("");
  const [keyword, setKeyword] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [baseName, setBaseName] = useState("");
  const [baseDesc, setBaseDesc] = useState("");
  const [baseBusy, setBaseBusy] = useState(false);
  const [detail, setDetail] = useState<KnowledgeDocumentDetail | null>(null);
  const [detailBusy, setDetailBusy] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [rejectComment, setRejectComment] = useState("");
  const [reviewTarget, setReviewTarget] = useState<KnowledgeDocument | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reconcileNote, setReconcileNote] = useState<string | null>(null);
  const [rebuildBase, setRebuildBase] = useState("");
  const [dropIndex, setDropIndex] = useState(false);
  const [indexBusy, setIndexBusy] = useState(false);

  const bases = useAdminQuery(listKnowledgeBases, "knowledge-bases");
  const documents = useAdminQuery(
    () => listKnowledgeDocuments({ knowledgeBaseId: baseId || undefined, status: status || undefined, q: keyword || undefined }),
    `knowledge-docs-${baseId}-${status}-${keyword}`,
  );
  const runs = useAdminQuery(() => listRetrievalRuns(15), "knowledge-runs");
  const evaluations = useAdminQuery(() => listEvaluations(5), "knowledge-evals");

  const refreshDocuments = async () => {
    await documents.reload();
    if (detail) {
      try {
        setDetail(await getKnowledgeDocument(detail.document.id));
      } catch {
        setDetail(null);
      }
    }
  };

  const runAction = async (busyKey: string, task: () => Promise<string>) => {
    setDetailBusy(busyKey);
    setActionError(null);
    setNotice(null);
    try {
      setNotice(await task());
      await refreshDocuments();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setDetailBusy(null);
    }
  };

  const onCreateBase = async () => {
    if (!baseName.trim()) return;
    setBaseBusy(true);
    setActionError(null);
    try {
      await createKnowledgeBase({ name: baseName.trim(), description: baseDesc.trim() || null });
      setBaseName("");
      setBaseDesc("");
      setNotice("已创建知识库。");
      await bases.reload();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBaseBusy(false);
    }
  };

  const openDetail = async (document: KnowledgeDocument) => {
    setDetailBusy(document.id);
    setActionError(null);
    try {
      setDetail(await getKnowledgeDocument(document.id));
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setDetailBusy(null);
    }
  };

  const onReview = async (document: KnowledgeDocument, approved: boolean) => {
    await runAction(`review-${document.id}`, async () => {
      await reviewKnowledgeDocument(document.id, approved, approved ? undefined : rejectComment.trim() || undefined);
      setReviewTarget(null);
      setRejectComment("");
      return approved ? "已通过审核，文档进入可检索范围。" : "已拒绝该文档，检索不会再引用它。";
    });
  };

  const onIndexRebuild = async () => {
    setIndexBusy(true);
    setActionError(null);
    try {
      const result = await rebuildKnowledgeIndex({
        knowledgeBaseId: rebuildBase || undefined,
        dropIndex,
      });
      setNotice(`已提交索引重建任务，入队 ${result.enqueued} 个版本。`);
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setIndexBusy(false);
    }
  };

  const onReconcile = async () => {
    setIndexBusy(true);
    setActionError(null);
    try {
      const result = await reconcileKnowledgeIndex();
      setReconcileNote(
        `核对文档 ${result.checked_documents} 个、版本 ${result.checked_versions} 个；` +
          `入队重建 ${result.reindex_enqueued} 个，清理分块 ${result.deleted_chunks} 个。` +
          (result.note ? ` ${result.note}` : ""),
      );
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setIndexBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Knowledge"
        title="知识库管理"
        description="文档只统计检索与处理元数据；正文内容不在此展示。审核通过且索引就绪的文档才进入线上检索。"
        actions={
          <button
            type="button"
            onClick={() => {
              void bases.reload();
              void documents.reload();
              void runs.reload();
              void evaluations.reload();
            }}
            className={secondaryButton}
          >
            刷新
          </button>
        }
      />

      <Notice tone="info">
        管理端暂未提供文件上传接口，文档入库需由后端提供上传通道后在此接入。当前页面覆盖入库后的处理、审核、索引与检索质量。
      </Notice>

      {notice ? <Notice tone="success">{notice}</Notice> : null}
      {actionError ? <Notice tone="error">{actionError}</Notice> : null}

      <div className="grid gap-4 lg:grid-cols-3">
        <SectionCard
          title="知识库"
          hint="文档按知识库分组；空库不会出现在检索范围内。"
          action={
            <button type="button" onClick={bases.reload} className={subtleButton}>
              刷新
            </button>
          }
        >
          {bases.loading ? <LoadingState rows={2} /> : null}
          {bases.error ? <ErrorState error={bases.error} onRetry={bases.reload} /> : null}
          {bases.data ? (
            bases.data.length === 0 ? (
              <EmptyState title="还没有知识库" description="先创建一个知识库，再导入文档。" />
            ) : (
              <ul className="space-y-2">
                {bases.data.map((base) => (
                  <li
                    key={base.id}
                    className={`rounded-xl border px-3 py-2.5 ${
                      baseId === base.id ? "border-brand bg-brand-soft/50" : "border-line"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => setBaseId(baseId === base.id ? "" : base.id)}
                      className="flex w-full items-start justify-between gap-2 text-left"
                    >
                      <span className="min-w-0">
                        <span className="block truncate text-sm font-medium text-ink">{base.name}</span>
                        <span className="mt-0.5 block text-xs text-muted">
                          {base.description ?? "暂无描述"}
                        </span>
                      </span>
                      <StatusPill tone={base.status === "active" ? "brand" : "muted"}>
                        {base.status}
                      </StatusPill>
                    </button>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>

        <SectionCard title="新建知识库" hint="名称用于后台区分来源，不影响对外展示。">
          <div className="space-y-3">
            <FormField label="名称">
              <input
                value={baseName}
                onChange={(event) => setBaseName(event.target.value)}
                className={inputClass}
                placeholder="例如：焦虑自助手册"
              />
            </FormField>
            <FormField label="描述" hint="可选">
              <input
                value={baseDesc}
                onChange={(event) => setBaseDesc(event.target.value)}
                className={inputClass}
                placeholder="适用范围与来源说明"
              />
            </FormField>
            <button
              type="button"
              onClick={() => void onCreateBase()}
              disabled={baseBusy || !baseName.trim()}
              className={primaryButton}
            >
              {baseBusy ? "创建中…" : "创建知识库"}
            </button>
          </div>
        </SectionCard>

        <SectionCard title="索引维护" hint="重建与对账都会写入后台任务，进度可在任务监控查看。">
          <div className="space-y-3">
            <FormField label="重建范围" hint="留空表示全部知识库">
              <select
                value={rebuildBase}
                onChange={(event) => setRebuildBase(event.target.value)}
                className={inputClass}
              >
                <option value="">全部知识库</option>
                {(bases.data ?? []).map((base) => (
                  <option key={base.id} value={base.id}>
                    {base.name}
                  </option>
                ))}
              </select>
            </FormField>
            <label className="flex items-center gap-2 text-xs text-muted">
              <input
                type="checkbox"
                checked={dropIndex}
                onChange={(event) => setDropIndex(event.target.checked)}
                className="h-4 w-4 rounded border-line"
              />
              重建前先清空现有索引（谨慎）
            </label>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void onIndexRebuild()}
                disabled={indexBusy}
                className={secondaryButton}
              >
                提交重建
              </button>
              <button
                type="button"
                onClick={() => void onReconcile()}
                disabled={indexBusy}
                className={secondaryButton}
              >
                执行对账
              </button>
            </div>
            {reconcileNote ? (
              <p className="rounded-lg bg-canvas px-3 py-2 text-xs leading-relaxed text-muted">
                {reconcileNote}
              </p>
            ) : null}
          </div>
        </SectionCard>
      </div>

      <SectionCard
        title="文档列表"
        hint="状态与审核结果均来自服务端，前端不做推断。"
        action={
          <div className="flex flex-wrap items-center gap-2">
            <select
              value={baseId}
              onChange={(event) => setBaseId(event.target.value)}
              aria-label="按知识库筛选"
              className={`${inputClass} w-auto`}
            >
              <option value="">全部知识库</option>
              {(bases.data ?? []).map((base) => (
                <option key={base.id} value={base.id}>
                  {base.name}
                </option>
              ))}
            </select>
            <select
              value={status}
              onChange={(event) => setStatus(event.target.value)}
              aria-label="按状态筛选"
              className={`${inputClass} w-auto`}
            >
              <option value="">全部状态</option>
              {DOC_STATUS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
            <form
              className="flex gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                setKeyword(searchInput.trim());
              }}
            >
              <input
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="搜索标题"
                aria-label="搜索文档标题"
                className={`${inputClass} w-40`}
              />
              <button type="submit" className={subtleButton}>
                搜索
              </button>
            </form>
          </div>
        }
      >
        {documents.loading ? <LoadingState rows={3} /> : null}
        {documents.error ? <ErrorState error={documents.error} onRetry={documents.reload} /> : null}
        {documents.data && !documents.loading ? (
          documents.data.length === 0 ? (
            <EmptyState title="没有匹配的文档" description="调整筛选条件，或等待入库任务完成。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] border-collapse">
                <thead>
                  <tr className="border-b border-line">
                    <th className={tableHeadCell}>标题</th>
                    <th className={tableHeadCell}>状态</th>
                    <th className={tableHeadCell}>审核</th>
                    <th className={tableHeadCell}>分块</th>
                    <th className={tableHeadCell}>更新时间</th>
                    <th className={tableHeadCell}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {documents.data.map((document) => {
                    const meta = docStatusMeta(document.status);
                    const review = REVIEW_STATUS[document.review_status];
                    return (
                      <tr key={document.id} className="border-b border-line/70">
                        <td className={tableCell}>
                          <span className="block max-w-[22rem] truncate">{document.title}</span>
                          {document.source_publisher ? (
                            <span className="mt-0.5 block text-xs text-muted">
                              {document.source_publisher}
                            </span>
                          ) : null}
                        </td>
                        <td className={tableCell}>
                          <StatusPill tone={meta.tone}>{meta.label}</StatusPill>
                        </td>
                        <td className={tableCell}>
                          <StatusPill tone={review?.tone ?? "muted"}>
                            {review?.label ?? document.review_status}
                          </StatusPill>
                        </td>
                        <td className={`${tableCell} tabular-nums`}>{document.chunk_count}</td>
                        <td className={`${tableCell} text-xs text-muted`}>
                          {formatDateTime(document.updated_at)}
                        </td>
                        <td className={tableCell}>
                          <button
                            type="button"
                            onClick={() => void openDetail(document)}
                            disabled={detailBusy === document.id}
                            className={subtleButton}
                          >
                            {detailBusy === document.id ? "加载中…" : "详情"}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )
        ) : null}
      </SectionCard>

      {detail ? (
        <SectionCard
          title={`文档详情 · ${detail.document.title}`}
          hint="处理版本与任务来自服务端，失败原因仅展示错误码。"
          action={
            <button type="button" onClick={() => setDetail(null)} className={subtleButton}>
              关闭
            </button>
          }
        >
          <div className="grid gap-2 text-sm sm:grid-cols-2">
            <p className="text-muted">
              状态：<span className="text-ink">{docStatusMeta(detail.document.status).label}</span>
            </p>
            <p className="text-muted">
              审核：
              <span className="text-ink">
                {REVIEW_STATUS[detail.document.review_status]?.label ?? detail.document.review_status}
              </span>
            </p>
            <p className="text-muted">
              当前版本：<span className="text-ink">{detail.document.current_version ?? "—"}</span>
            </p>
            <p className="text-muted">
              已发布版本：<span className="text-ink">{detail.document.published_version ?? "—"}</span>
            </p>
            <p className="text-muted">
              来源：<span className="text-ink">{detail.document.source_title ?? "—"}</span>
            </p>
            <p className="text-muted">
              适用范围：<span className="text-ink">{detail.document.applicable_scope ?? "—"}</span>
            </p>
            <p className="text-muted">
              版权说明：<span className="text-ink">{detail.document.copyright_note ?? "—"}</span>
            </p>
            <p className="text-muted">
              错误码：<span className="text-ink">{detail.document.error_code ?? "—"}</span>
            </p>
          </div>

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() =>
                void runAction(`approve-${detail.document.id}`, async () => {
                  await reviewKnowledgeDocument(detail.document.id, true);
                  return "已通过审核。";
                })
              }
              disabled={detailBusy !== null}
              className={primaryButton}
            >
              审核通过
            </button>
            <button
              type="button"
              onClick={() => setReviewTarget(detail.document)}
              disabled={detailBusy !== null}
              className={secondaryButton}
            >
              审核拒绝
            </button>
            <button
              type="button"
              onClick={() =>
                void runAction(`reindex-${detail.document.id}`, async () => {
                  const result = await reindexKnowledgeDocument(detail.document.id);
                  return `已提交重建，入队 ${result.enqueued} 个版本。`;
                })
              }
              disabled={detailBusy !== null}
              className={secondaryButton}
            >
              重建索引
            </button>
            {detail.document.status === "archived" ? (
              <button
                type="button"
                onClick={() =>
                  void runAction(`restore-${detail.document.id}`, async () => {
                    await restoreKnowledgeDocument(detail.document.id);
                    return "已恢复该文档。";
                  })
                }
                disabled={detailBusy !== null}
                className={secondaryButton}
              >
                恢复文档
              </button>
            ) : (
              <button
                type="button"
                onClick={() =>
                  void runAction(`archive-${detail.document.id}`, async () => {
                    await archiveKnowledgeDocument(detail.document.id);
                    return "已归档，检索不再引用该文档。";
                  })
                }
                disabled={detailBusy !== null}
                className={secondaryButton}
              >
                归档
              </button>
            )}
            {confirmDelete === detail.document.id ? (
              <>
                <button
                  type="button"
                  onClick={() =>
                    void runAction(`delete-${detail.document.id}`, async () => {
                      await deleteKnowledgeDocument(detail.document.id);
                      setDetail(null);
                      setConfirmDelete(null);
                      return "已删除该文档。";
                    })
                  }
                  disabled={detailBusy !== null}
                  className={dangerButton}
                >
                  确认删除
                </button>
                <button type="button" onClick={() => setConfirmDelete(null)} className={subtleButton}>
                  取消
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmDelete(detail.document.id)}
                className={dangerButton}
              >
                删除
              </button>
            )}
          </div>

          {reviewTarget?.id === detail.document.id ? (
            <div className="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-3">
              <p className="text-xs text-danger-strong">填写拒绝原因（会写入审核记录）</p>
              <textarea
                value={rejectComment}
                onChange={(event) => setRejectComment(event.target.value)}
                rows={2}
                maxLength={500}
                className={`${inputClass} mt-2`}
                placeholder="例如：来源不明确，缺少适用人群说明"
              />
              <div className="mt-2 flex gap-2">
                <button
                  type="button"
                  onClick={() => void onReview(detail.document, false)}
                  disabled={detailBusy !== null}
                  className={dangerButton}
                >
                  提交拒绝
                </button>
                <button type="button" onClick={() => setReviewTarget(null)} className={subtleButton}>
                  取消
                </button>
              </div>
            </div>
          ) : null}

          <div className="mt-5 grid gap-4 lg:grid-cols-2">
            <div>
              <p className="text-xs font-medium text-ink">处理版本</p>
              {detail.versions.length === 0 ? (
                <p className="mt-2 text-xs text-muted">暂无版本。</p>
              ) : (
                <ul className="mt-2 space-y-2">
                  {detail.versions.map((version) => (
                    <li key={version.id} className="rounded-xl bg-canvas px-3 py-2 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-ink">v{version.version}</span>
                        <StatusPill tone={version.index_status === "ready" ? "brand" : "muted"}>
                          {version.status} · {version.index_status}
                        </StatusPill>
                      </div>
                      <p className="mt-1 text-muted">
                        分块 {version.chunk_count ?? 0} · 页数 {version.page_count ?? "—"}
                        {version.error_code ? ` · 错误码 ${version.error_code}` : ""}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <p className="text-xs font-medium text-ink">入库任务</p>
              {detail.jobs.length === 0 ? (
                <p className="mt-2 text-xs text-muted">暂无任务。</p>
              ) : (
                <ul className="mt-2 space-y-2">
                  {detail.jobs.map((job) => (
                    <li key={job.id} className="rounded-xl bg-canvas px-3 py-2 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-ink">
                          {job.stage} · 第 {job.attempt} 次
                        </span>
                        <StatusPill tone={job.status === "failed" ? "danger" : "muted"}>
                          {job.status}
                        </StatusPill>
                      </div>
                      <p className="mt-1 text-muted">
                        {formatDateTime(job.started_at)} → {formatDateTime(job.finished_at)}
                        {job.error_code ? ` · ${job.error_code}` : ""}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </SectionCard>
      ) : null}

      <SectionCard title="检索运行记录" hint="仅展示查询长度与哈希，不保存用户原始问句。">
        {runs.loading ? <LoadingState rows={2} /> : null}
        {runs.error ? <ErrorState error={runs.error} onRetry={runs.reload} /> : null}
        {runs.data && !runs.loading ? (
          runs.data.length === 0 ? (
            <EmptyState title="暂无检索记录" description="有用户触发知识检索后会出现在这里。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[680px] border-collapse">
                <thead>
                  <tr className="border-b border-line">
                    <th className={tableHeadCell}>质量</th>
                    <th className={tableHeadCell}>候选 / 结果</th>
                    <th className={tableHeadCell}>耗时</th>
                    <th className={tableHeadCell}>模型</th>
                    <th className={tableHeadCell}>时间</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.data.map((run) => (
                    <tr key={run.id} className="border-b border-line/70">
                      <td className={tableCell}>
                        <StatusPill
                          tone={
                            run.quality === "high" || run.quality === "ok"
                              ? "brand"
                              : run.quality === "low"
                                ? "warn"
                                : "muted"
                          }
                        >
                          {run.quality}
                        </StatusPill>
                      </td>
                      <td className={`${tableCell} tabular-nums`}>
                        {run.candidate_count} / {run.result_count}
                      </td>
                      <td className={`${tableCell} tabular-nums`}>
                        {run.latency_ms !== null ? `${run.latency_ms}ms` : "—"}
                      </td>
                      <td className={`${tableCell} text-xs text-muted`}>
                        {run.embedding_model ?? "—"}
                        {run.rerank_model ? ` · ${run.rerank_model}` : ""}
                      </td>
                      <td className={`${tableCell} text-xs text-muted`}>
                        {formatDateTime(run.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        ) : null}
      </SectionCard>

      <SectionCard title="检索质量评估" hint="指标来自离线评估数据集，不是线上实时结果。">
        {evaluations.loading ? <LoadingState rows={2} /> : null}
        {evaluations.error ? <ErrorState error={evaluations.error} onRetry={evaluations.reload} /> : null}
        {evaluations.data && !evaluations.loading ? (
          evaluations.data.length === 0 ? (
            <EmptyState title="暂无评估结果" description="完成一次离线评估后会展示指标。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[680px] border-collapse">
                <thead>
                  <tr className="border-b border-line">
                    <th className={tableHeadCell}>数据集</th>
                    <th className={tableHeadCell}>K</th>
                    <th className={tableHeadCell}>Recall@K</th>
                    <th className={tableHeadCell}>MRR</th>
                    <th className={tableHeadCell}>NDCG@K</th>
                    <th className={tableHeadCell}>时间</th>
                  </tr>
                </thead>
                <tbody>
                  {evaluations.data.map((row) => (
                    <tr key={row.id} className="border-b border-line/70">
                      <td className={tableCell}>
                        {row.dataset_name}
                        <span className="mt-0.5 block text-xs text-muted">{row.dataset_version}</span>
                      </td>
                      <td className={`${tableCell} tabular-nums`}>{row.k}</td>
                      <td className={`${tableCell} tabular-nums`}>{row.recall_at_k.toFixed(3)}</td>
                      <td className={`${tableCell} tabular-nums`}>{row.mrr.toFixed(3)}</td>
                      <td className={`${tableCell} tabular-nums`}>{row.ndcg_at_k.toFixed(3)}</td>
                      <td className={`${tableCell} text-xs text-muted`}>
                        {formatDateTime(row.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        ) : null}
      </SectionCard>
    </div>
  );
}
