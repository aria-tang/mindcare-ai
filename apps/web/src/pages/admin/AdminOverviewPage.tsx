/** 运营概览：24 小时窗口内的用户、会话、安全与任务状态。 */

import { Link } from "react-router-dom";

import { fetchOverview, listAuditLogs } from "../../features/admin/api";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  ErrorState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatCard,
  StatusPill,
  subtleButton,
} from "../../components/states";
import { formatDateTime } from "../../lib/format";

function CountRow({ label, value }: { label: string; value: number }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-line py-1.5 last:border-b-0">
      <span className="text-xs text-muted">{label}</span>
      <span className="text-sm tabular-nums text-ink">{value}</span>
    </div>
  );
}

function CountBlock({
  title,
  counts,
  hint = "按状态聚合",
}: {
  title: string;
  counts: Record<string, number>;
  hint?: string;
}) {
  const entries = Object.entries(counts);
  return (
    <SectionCard title={title} hint={hint}>
      {entries.length === 0 ? (
        <p className="text-xs text-muted">暂无数据</p>
      ) : (
        entries.map(([key, value]) => <CountRow key={key} label={key} value={value} />)
      )}
    </SectionCard>
  );
}

export function AdminOverviewPage() {
  const { data, error, loading, reload } = useAdminQuery(fetchOverview, "overview");
  const audit = useAdminQuery(() => listAuditLogs({ limit: 5 }), "overview-audit");

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Dashboard"
        title="运营概览"
        description="只统计元数据，不包含任何会话正文。窗口口径见接口返回的 window_hours。"
        actions={
          <button type="button" onClick={reload} className={subtleButton}>
            刷新
          </button>
        }
      />

      {loading && !data ? <LoadingState label="正在加载运营数据…" rows={4} /> : null}
      {error ? <ErrorState error={error} onRetry={reload} /> : null}

      {data ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="用户总数"
              value={String(data.users.total)}
              hint={`启用 ${data.users.active} · 停用 ${data.users.suspended}`}
            />
            <StatCard label="会话总数" value={String(data.conversations.total)} />
            <StatCard
              label={`消息数（${data.window_hours}h）`}
              value={String(data.messages_24h)}
            />
            <StatCard
              label={`模型调用失败率（${data.window_hours}h）`}
              value={`${(data.model_calls_24h.failure_rate * 100).toFixed(1)}%`}
              hint={`失败 ${data.model_calls_24h.failed} / 共 ${data.model_calls_24h.total}${
                data.model_calls_24h.avg_latency_ms !== null
                  ? ` · 平均 ${data.model_calls_24h.avg_latency_ms}ms`
                  : ""
              }`}
              tone={data.model_calls_24h.failure_rate > 0.05 ? "warning" : "default"}
            />
          </div>

          <SectionCard
            title="安全事件"
            hint="高风险包含 S3 与 S4，仅展示计数，不展示触发内容"
            action={
              data.safety_events_24h.high_risk > 0 ? (
                <StatusPill tone="danger">高风险 {data.safety_events_24h.high_risk}</StatusPill>
              ) : (
                <StatusPill tone="brand">无高风险</StatusPill>
              )
            }
          >
            <div className="grid gap-x-8 sm:grid-cols-2">
              <CountRow label="事件总数" value={data.safety_events_24h.total} />
              {Object.entries(data.safety_events_24h.by_risk).map(([risk, count]) => (
                <CountRow key={risk} label={risk} value={count} />
              ))}
            </div>
          </SectionCard>

          <div className="grid gap-4 lg:grid-cols-3">
            <CountBlock title="Agent 执行" counts={data.agent_executions_24h} />
            <CountBlock
              title="Outbox 事件"
              counts={data.outbox}
              hint="异常任务可在任务监控中查看详情"
            />
            <CountBlock title="关怀任务" counts={data.care_tasks} />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <CountBlock title="知识入库任务" counts={data.knowledge_jobs} />
            <SectionCard
              title="任务监控"
              hint="任务只读，状态以服务端为准。"
              action={
                <Link to="/admin/tasks" className={subtleButton}>
                  进入任务监控
                </Link>
              }
            >
              <CountRow label="Outbox 任务（按状态）" value={Object.values(data.outbox).reduce((a, b) => a + b, 0)} />
              <CountRow label="关怀任务（按状态）" value={Object.values(data.care_tasks).reduce((a, b) => a + b, 0)} />
              <CountRow
                label="知识入库任务（按状态）"
                value={Object.values(data.knowledge_jobs).reduce((a, b) => a + b, 0)}
              />
              <CountRow label="通知数（24h）" value={data.notifications_24h} />
              <CountRow label="后台账号总数" value={data.admins.total} />
              <CountRow label="后台账号启用" value={data.admins.active} />
              <p className="mt-3 text-xs text-muted">生成时间：{formatDateTime(data.generated_at)}</p>
            </SectionCard>
          </div>

          <SectionCard
            title="近期审计事件"
            hint="审计日志只读，不可修改或删除。"
            action={
              <Link to="/admin/audit-logs" className={subtleButton}>
                查看全部
              </Link>
            }
          >
            {audit.loading ? <LoadingState rows={2} /> : null}
            {audit.error ? <ErrorState error={audit.error} onRetry={audit.reload} /> : null}
            {audit.data && !audit.loading ? (
              audit.data.items.length === 0 ? (
                <p className="text-sm text-muted">暂无审计事件。</p>
              ) : (
                <ul className="divide-y divide-line">
                  {audit.data.items.map((item) => (
                    <li key={item.id} className="flex items-start justify-between gap-3 py-2 first:pt-0 last:pb-0">
                      <div className="min-w-0">
                        <p className="truncate text-sm text-ink">{item.action}</p>
                        <p className="mt-0.5 text-xs text-muted">
                          {item.actor ?? item.actor_type} · {item.resource_type}
                          {item.resource_id ? ` / ${item.resource_id}` : ""}
                        </p>
                      </div>
                      <div className="shrink-0 text-right">
                        <StatusPill tone={item.result === "success" ? "brand" : "danger"}>
                          {item.result}
                        </StatusPill>
                        <p className="mt-1 text-xs text-muted">{formatDateTime(item.created_at)}</p>
                      </div>
                    </li>
                  ))}
                </ul>
              )
            ) : null}
          </SectionCard>
        </>
      ) : null}
    </div>
  );
}
