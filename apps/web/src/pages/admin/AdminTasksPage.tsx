/** 任务监控：Outbox、关怀与知识入库任务的只读视图。 */

import { Fragment, useState } from "react";

import {
  type AdminTask,
  fetchOverview,
  listTasks,
} from "../../features/admin/api";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatCard,
  StatusPill,
  inputClass,
  secondaryButton,
  subtleButton,
  tableCell,
  tableHeadCell,
} from "../../components/states";
import { formatDateTime } from "../../lib/format";

const SOURCES = [
  { value: "", label: "全部来源" },
  { value: "outbox", label: "Outbox" },
  { value: "care", label: "关怀任务" },
  { value: "knowledge", label: "知识入库" },
];

/** 状态枚举以后端为准，这里只做展示分组，不推断任务是否真的执行成功。 */
function statusTone(status: string): "brand" | "muted" | "warn" | "danger" | "success" {
  const value = status.toLowerCase();
  if (/(fail|error|dead|abort)/.test(value)) return "danger";
  if (/(pend|wait|queue|schedul|retry|delay)/.test(value)) return "warn";
  if (/(run|process|active|start)/.test(value)) return "brand";
  if (/(success|done|complete|sent|deliver|ok)/.test(value)) return "success";
  return "muted";
}

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-line py-1.5 last:border-b-0">
      <span className="text-xs text-muted">{label}</span>
      <span className="max-w-[70%] text-right text-xs break-all text-ink">{value}</span>
    </div>
  );
}

function CountSummary({ title, counts }: { title: string; counts: Record<string, number> }) {
  const entries = Object.entries(counts);
  return (
    <div className="rounded-2xl border border-line bg-surface p-4">
      <p className="text-xs text-muted">{title}</p>
      {entries.length === 0 ? (
        <p className="mt-2 text-sm text-muted">暂无任务</p>
      ) : (
        <ul className="mt-2 space-y-1">
          {entries.map(([status, count]) => (
            <li key={status} className="flex items-center justify-between gap-3 text-sm">
              <StatusPill tone={statusTone(status)}>{status}</StatusPill>
              <span className="tabular-nums text-ink">{count}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function AdminTasksPage() {
  const [source, setSource] = useState("");
  const [status, setStatus] = useState("");
  const [statusInput, setStatusInput] = useState("");
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const overview = useAdminQuery(fetchOverview, "tasks-overview");
  const tasks = useAdminQuery(
    () =>
      listTasks({
        source: source || undefined,
        status: status || undefined,
        limit: 50,
      }),
    `tasks-${source}-${status}`,
  );

  const items: AdminTask[] = tasks.data?.items ?? [];
  const failedCount = items.filter((item) => statusTone(item.status) === "danger").length;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Operations"
        title="任务监控"
        description="异步任务的执行状态以后端为准。这里不触发重跑，也不修改任务状态。"
        actions={
          <button type="button" onClick={tasks.reload} className={secondaryButton}>
            刷新列表
          </button>
        }
      />

      {overview.data ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard
            label="窗口口径"
            value={`${overview.data.window_hours}h`}
            hint={`生成于 ${formatDateTime(overview.data.generated_at)}`}
          />
          <StatCard
            label="通知数"
            value={String(overview.data.notifications_24h)}
            hint="站内通知投递计数"
          />
          <StatCard
            label="当前筛选中的异常任务"
            value={String(failedCount)}
            hint="仅统计当前列表，状态含失败/错误关键字"
            tone={failedCount > 0 ? "danger" : "default"}
          />
          <StatCard
            label="模型调用失败率"
            value={`${(overview.data.model_calls_24h.failure_rate * 100).toFixed(1)}%`}
            hint={`失败 ${overview.data.model_calls_24h.failed} / 共 ${overview.data.model_calls_24h.total}`}
            tone={overview.data.model_calls_24h.failure_rate > 0.05 ? "warning" : "default"}
          />
        </div>
      ) : null}

      {overview.error ? <ErrorState error={overview.error} onRetry={overview.reload} /> : null}

      {overview.data ? (
        <div className="grid gap-4 lg:grid-cols-3">
          <CountSummary title="Outbox 事件" counts={overview.data.outbox} />
          <CountSummary title="关怀任务" counts={overview.data.care_tasks} />
          <CountSummary title="知识入库任务" counts={overview.data.knowledge_jobs} />
        </div>
      ) : null}

      <SectionCard
        title="任务列表"
        hint="按来源与状态筛选；点击「详情」查看单条任务的公开字段。"
        action={
          <div className="flex flex-wrap items-center gap-2">
            <select
              value={source}
              onChange={(event) => {
                setSource(event.target.value);
                setExpandedId(null);
              }}
              aria-label="按来源筛选"
              className={`${inputClass} w-auto`}
            >
              {SOURCES.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
            <form
              className="flex items-center gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                setStatus(statusInput.trim());
                setExpandedId(null);
              }}
            >
              <input
                value={statusInput}
                onChange={(event) => setStatusInput(event.target.value)}
                placeholder="状态，如 failed"
                aria-label="按状态筛选"
                className={`${inputClass} w-36`}
              />
              <button type="submit" className={subtleButton}>
                筛选
              </button>
            </form>
          </div>
        }
      >
        {tasks.loading ? <LoadingState label="正在加载任务…" rows={3} /> : null}
        {tasks.error ? <ErrorState error={tasks.error} onRetry={tasks.reload} /> : null}
        {tasks.data && !tasks.loading ? (
          items.length === 0 ? (
            <EmptyState
              title="当前筛选下没有任务"
              description="可以切换来源或清空状态筛选再看一次。"
              action={
                <button
                  type="button"
                  onClick={() => {
                    setSource("");
                    setStatus("");
                    setStatusInput("");
                  }}
                  className={secondaryButton}
                >
                  重置筛选
                </button>
              }
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[720px] border-collapse">
                <thead>
                  <tr className="border-b border-line">
                    <th className={tableHeadCell}>来源</th>
                    <th className={tableHeadCell}>类型</th>
                    <th className={tableHeadCell}>状态</th>
                    <th className={tableHeadCell}>尝试次数</th>
                    <th className={tableHeadCell}>计划时间</th>
                    <th className={tableHeadCell}>创建时间</th>
                    <th className={tableHeadCell}>异常</th>
                    <th className={tableHeadCell}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => {
                    const expanded = expandedId === `${item.source}-${item.id}`;
                    return (
                      <Fragment key={`${item.source}-${item.id}`}>
                        <tr className="border-b border-line/70">
                          <td className={tableCell}>{item.source}</td>
                          <td className={tableCell}>{item.kind}</td>
                          <td className={tableCell}>
                            <StatusPill tone={statusTone(item.status)}>{item.status}</StatusPill>
                          </td>
                          <td className={`${tableCell} tabular-nums`}>{item.attempts}</td>
                          <td className={`${tableCell} text-xs text-muted`}>
                            {formatDateTime(item.scheduled_at)}
                          </td>
                          <td className={`${tableCell} text-xs text-muted`}>
                            {formatDateTime(item.created_at)}
                          </td>
                          <td className={`${tableCell} text-xs`}>
                            {item.error_code ? (
                              <span className="text-danger-strong">{item.error_code}</span>
                            ) : (
                              <span className="text-muted">—</span>
                            )}
                          </td>
                          <td className={tableCell}>
                            <button
                              type="button"
                              onClick={() => setExpandedId(expanded ? null : `${item.source}-${item.id}`)}
                              className={subtleButton}
                            >
                              {expanded ? "收起" : "详情"}
                            </button>
                          </td>
                        </tr>
                        {expanded ? (
                          <tr className="border-b border-line bg-canvas">
                            <td colSpan={8} className="px-4 py-3">
                              <div className="grid gap-x-8 sm:grid-cols-2">
                                <DetailRow label="任务 ID" value={item.id} />
                                <DetailRow label="来源 / 类型" value={`${item.source} / ${item.kind}`} />
                                <DetailRow label="状态" value={item.status} />
                                <DetailRow label="尝试次数" value={String(item.attempts)} />
                                <DetailRow label="计划时间" value={formatDateTime(item.scheduled_at)} />
                                <DetailRow label="创建时间" value={formatDateTime(item.created_at)} />
                                <DetailRow label="错误码" value={item.error_code ?? "—"} />
                              </div>
                              <p className="mt-2 text-xs text-muted">
                                完整错误堆栈与业务载荷不在管理端展示，如需排查请结合 trace 与后端日志。
                              </p>
                            </td>
                          </tr>
                        ) : null}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )
        ) : null}
      </SectionCard>
    </div>
  );
}
