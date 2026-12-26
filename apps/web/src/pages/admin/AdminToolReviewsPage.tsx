/** 工具审核工作台：待审核版本、执行审批、审核历史与反馈概况。 */

import { useState } from "react";
import { Link } from "react-router-dom";

import {
  decideToolApproval,
  fetchToolFeedback,
  getAdminTool,
  listAdminTools,
  listToolApprovals,
  reviewToolVersion,
  type AdminTool,
  type ToolApproval,
  type ToolVersion,
} from "../../features/admin/tools-api";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  Notice,
  PageHeader,
  SectionCard,
  StatusPill,
  inputClass,
  primaryButton,
  secondaryButton,
  subtleButton,
  tableCell,
  tableHeadCell,
} from "../../components/states";
import { formatDateTime } from "../../lib/format";
import { normalizeError } from "../../lib/errors";
import { useResource } from "../../lib/use-resource";

type ReviewItem = { tool: AdminTool; version: ToolVersion };

type ReviewQueue = {
  pending: ReviewItem[];
  history: ReviewItem[];
  failures: string[];
};

/** 待审核队列：先按状态筛出工具，再取各自版本，只挑出待审核/已审核版本。 */
async function loadQueue(): Promise<ReviewQueue> {
  const tools = await listAdminTools({ status: "reviewing", limit: 20 });
  const details = await Promise.allSettled(tools.slice(0, 10).map((tool) => getAdminTool(tool.id)));
  const failures: string[] = [];
  const pending: ReviewItem[] = [];
  const history: ReviewItem[] = [];
  details.forEach((result, index) => {
    if (result.status === "rejected") {
      failures.push(tools[index].name);
      return;
    }
    result.value.versions.forEach((version) => {
      const item = { tool: result.value.tool, version };
      if (version.review_status === "pending") pending.push(item);
      else if (version.review_status === "approved" || version.review_status === "rejected") {
        history.push(item);
      }
    });
  });
  return { pending, history, failures };
}

const REVIEW_LABELS: Record<string, string> = {
  draft: "草稿",
  pending: "待审核",
  approved: "审核通过",
  rejected: "审核拒绝",
};

export function AdminToolReviewsPage() {
  const queue = useResource(loadQueue, []);
  const approvals = useAdminQuery(listToolApprovals, "tool-approvals");
  const feedback = useAdminQuery(fetchToolFeedback, "review-feedback");

  const [comment, setComment] = useState("");
  const [target, setTarget] = useState<ReviewItem | null>(null);
  const [approvalNote, setApprovalNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const onReview = async (item: ReviewItem, approved: boolean) => {
    setBusy(item.version.id);
    setActionError(null);
    setNotice(null);
    try {
      await reviewToolVersion(item.tool.id, item.version.id, approved, comment.trim() || undefined);
      setNotice(approved ? `已通过 ${item.tool.name} v${item.version.version}。` : `已拒绝 ${item.tool.name} v${item.version.version}。`);
      setTarget(null);
      setComment("");
      await queue.reload();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusy(null);
    }
  };

  const onDecideApproval = async (approval: ToolApproval, approved: boolean) => {
    setBusy(approval.id);
    setActionError(null);
    setNotice(null);
    try {
      await decideToolApproval(approval.id, approved, approvalNote.trim() || undefined);
      setNotice(approved ? "已批准该执行申请。" : "已拒绝该执行申请。");
      setApprovalNote("");
      await approvals.reload();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Review"
        title="工具审核工作台"
        description="审核动作会写入审计日志。审核通过只是允许发布的前提，发布仍需在工具库中单独执行。"
        actions={
          <>
            <Link to="/admin/tools" className={secondaryButton}>
              返回工具库
            </Link>
            <button type="button" onClick={() => void queue.reload()} className={secondaryButton}>
              刷新队列
            </button>
          </>
        }
      />

      {notice ? <Notice tone="success">{notice}</Notice> : null}
      {actionError ? <Notice tone="error">{actionError}</Notice> : null}
      {queue.data && queue.data.failures.length > 0 ? (
        <Notice tone="warning">以下工具详情加载失败：{queue.data.failures.join("、")}</Notice>
      ) : null}

      <SectionCard title="待审核版本" hint="只列出审核中的工具；审核理由会随记录保存。">
        {queue.loading ? <LoadingState rows={3} /> : null}
        {queue.error ? <ErrorState error={queue.error} onRetry={() => void queue.reload()} /> : null}
        {queue.data && !queue.loading ? (
          queue.data.pending.length === 0 ? (
            <EmptyState title="没有待审核版本" description="工具库中提交的版本会出现在这里。" />
          ) : (
            <ul className="space-y-3">
              {queue.data.pending.map((item) => (
                <li key={`${item.tool.id}-${item.version.id}`} className="rounded-xl border border-line px-4 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-sm font-medium text-ink">
                      {item.tool.name} <span className="text-muted">v{item.version.version}</span>
                    </p>
                    <StatusPill tone="warn">{REVIEW_LABELS[item.version.review_status]}</StatusPill>
                  </div>
                  <p className="mt-1 text-xs text-muted">
                    分类 {item.tool.category_code} · 风险 {item.tool.risk_level} · 预计{" "}
                    {item.tool.estimated_duration_minutes ?? "—"} 分钟
                  </p>
                  {item.version.safety_notes && item.version.safety_notes.length > 0 ? (
                    <p className="mt-2 rounded-lg bg-canvas px-3 py-2 text-xs leading-relaxed text-muted">
                      安全提示：{item.version.safety_notes.join("；")}
                    </p>
                  ) : null}
                  <div className="mt-2.5 flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void onReview(item, true)}
                      className={primaryButton}
                    >
                      审核通过
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => setTarget(item)}
                      className={secondaryButton}
                    >
                      审核拒绝
                    </button>
                  </div>
                  {target?.version.id === item.version.id ? (
                    <div className="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-3">
                      <p className="text-xs text-danger-strong">拒绝必须填写原因</p>
                      <textarea
                        value={comment}
                        onChange={(event) => setComment(event.target.value)}
                        rows={2}
                        maxLength={500}
                        className={`${inputClass} mt-2`}
                        placeholder="例如：缺少禁忌说明，步骤时长与预计时长不一致"
                      />
                      <div className="mt-2 flex gap-2">
                        <button
                          type="button"
                          disabled={busy !== null || !comment.trim()}
                          onClick={() => void onReview(item, false)}
                          className={secondaryButton}
                        >
                          提交拒绝
                        </button>
                        <button type="button" onClick={() => setTarget(null)} className={subtleButton}>
                          取消
                        </button>
                      </div>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          )
        ) : null}
      </SectionCard>

      <SectionCard title="待审批执行记录" hint="高风险工具的执行需要人工审批后才可继续。">
        {approvals.loading ? <LoadingState rows={2} /> : null}
        {approvals.error ? <ErrorState error={approvals.error} onRetry={approvals.reload} /> : null}
        {approvals.data && !approvals.loading ? (
          approvals.data.length === 0 ? (
            <EmptyState title="没有待审批记录" description="需要审批的执行申请会出现在这里。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[720px] border-collapse">
                <thead>
                  <tr className="border-b border-line">
                    <th className={tableHeadCell}>申请时间</th>
                    <th className={tableHeadCell}>过期时间</th>
                    <th className={tableHeadCell}>状态</th>
                    <th className={tableHeadCell}>审批备注</th>
                    <th className={tableHeadCell}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {approvals.data.map((approval) => (
                    <tr key={approval.id} className="border-b border-line/70">
                      <td className={`${tableCell} text-xs text-muted`}>
                        {formatDateTime(approval.requested_at)}
                      </td>
                      <td className={`${tableCell} text-xs text-muted`}>
                        {formatDateTime(approval.expires_at)}
                      </td>
                      <td className={tableCell}>
                        <StatusPill tone={approval.status === "pending" ? "warn" : "muted"}>
                          {approval.status}
                        </StatusPill>
                      </td>
                      <td className={tableCell}>
                        <input
                          value={approvalNote}
                          onChange={(event) => setApprovalNote(event.target.value)}
                          className={inputClass}
                          placeholder="可选"
                          aria-label="审批备注"
                        />
                      </td>
                      <td className={tableCell}>
                        <span className="flex flex-wrap gap-1.5">
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void onDecideApproval(approval, true)}
                            className={subtleButton}
                          >
                            批准
                          </button>
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void onDecideApproval(approval, false)}
                            className={subtleButton}
                          >
                            拒绝
                          </button>
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        ) : null}
      </SectionCard>

      <div className="grid gap-4 lg:grid-cols-2">
        <SectionCard title="审核历史" hint="来自已加载工具的版本审核结果。">
          {queue.data && !queue.loading ? (
            queue.data.history.length === 0 ? (
              <EmptyState title="暂无审核记录" description="完成一次审核后会保留历史。" />
            ) : (
              <ul className="divide-y divide-line">
                {queue.data.history.map((item) => (
                  <li
                    key={`${item.tool.id}-${item.version.id}-history`}
                    className="flex items-center justify-between gap-3 py-2 first:pt-0 last:pb-0"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm text-ink">
                        {item.tool.name} · v{item.version.version}
                      </p>
                      <p className="mt-0.5 text-xs text-muted">
                        发布时间 {formatDateTime(item.version.published_at)}
                      </p>
                    </div>
                    <StatusPill tone={item.version.review_status === "approved" ? "brand" : "danger"}>
                      {REVIEW_LABELS[item.version.review_status] ?? item.version.review_status}
                    </StatusPill>
                  </li>
                ))}
              </ul>
            )
          ) : (
            <LoadingState rows={2} />
          )}
        </SectionCard>

        <SectionCard title="反馈概况" hint={feedback.data?.note ?? "与工具库共用同一份反馈统计。"}>
          {feedback.loading ? <LoadingState rows={2} /> : null}
          {feedback.error ? <ErrorState error={feedback.error} onRetry={feedback.reload} /> : null}
          {feedback.data ? (
            <div className="space-y-3">
              <p className="text-sm text-ink">累计反馈 {feedback.data.total_feedback} 条</p>
              <div className="grid grid-cols-2 gap-2">
                {Object.entries(feedback.data.actions).map(([action, count]) => (
                  <div key={action} className="rounded-xl bg-canvas px-3 py-2">
                    <p className="text-xs text-muted">{action}</p>
                    <p className="mt-0.5 text-lg font-semibold tabular-nums text-ink">{count}</p>
                  </div>
                ))}
              </div>
              {feedback.data.top_rejection_reasons.length > 0 ? (
                <ul className="space-y-1">
                  {feedback.data.top_rejection_reasons.map(([reason, count]) => (
                    <li key={reason} className="flex items-center justify-between text-xs text-muted">
                      <span className="truncate">{reason}</span>
                      <span className="tabular-nums">{count}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </SectionCard>
      </div>
    </div>
  );
}
