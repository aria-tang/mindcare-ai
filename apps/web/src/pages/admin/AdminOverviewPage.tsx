/** 运营概览：24 小时窗口内的用户、会话、安全与任务状态。 */

import { fetchOverview } from "../../features/admin/api";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  ErrorState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusPill,
} from "../../components/states";

function StatCard({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-2xl border border-line bg-surface p-4">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-2 text-2xl font-semibold text-ink">{value}</p>
      {hint ? <p className="mt-1 text-xs text-muted">{hint}</p> : null}
    </div>
  );
}

function CountRow({ label, value }: { label: string; value: number }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-line py-1.5 last:border-b-0">
      <span className="text-xs text-muted">{label}</span>
      <span className="text-sm text-ink">{value}</span>
    </div>
  );
}

function CountBlock({ title, counts }: { title: string; counts: Record<string, number> }) {
  const entries = Object.entries(counts);
  return (
    <SectionCard title={title} hint="按状态聚合">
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

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Dashboard"
        title="运营概览"
        description="只统计元数据，不包含任何会话正文。窗口口径见接口返回的 window_hours。"
        actions={
          <button type="button" className="text-xs text-muted underline" onClick={reload}>
            刷新
          </button>
        }
      />

      {loading && !data ? <LoadingState /> : null}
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
            <CountBlock title="Outbox 事件" counts={data.outbox} />
            <CountBlock title="关怀任务" counts={data.care_tasks} />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <CountBlock title="知识入库任务" counts={data.knowledge_jobs} />
            <SectionCard title="其他指标">
              <CountRow label="通知数（24h）" value={data.notifications_24h} />
              <CountRow label="后台账号总数" value={data.admins.total} />
              <CountRow label="后台账号启用" value={data.admins.active} />
              <p className="mt-3 text-xs text-muted">生成时间：{data.generated_at}</p>
            </SectionCard>
          </div>
        </>
      ) : null}
    </div>
  );
}
