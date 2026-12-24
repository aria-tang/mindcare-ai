/** 审计日志：按动作/资源/结果过滤，展开可见脱敏前后的元数据快照。 */

import { useState } from "react";

import { listAuditLogs } from "../../features/admin/api";
import { formatJson, formatTime } from "../../features/admin/format";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusPill,
  inputClass,
  primaryButton,
  secondaryButton,
} from "../../components/states";

const PAGE_SIZE = 30;

const RESULT_OPTIONS = [
  { value: "", label: "全部结果" },
  { value: "success", label: "成功" },
  { value: "failed", label: "失败" },
  { value: "denied", label: "被拒绝" },
];

export function AdminAuditLogsPage() {
  const [actionInput, setActionInput] = useState("");
  const [resourceTypeInput, setResourceTypeInput] = useState("");
  const [actorInput, setActorInput] = useState("");
  const [result, setResult] = useState("");
  const [filters, setFilters] = useState({ action: "", resourceType: "", actor: "" });
  const [offset, setOffset] = useState(0);
  const [expanded, setExpanded] = useState<string | null>(null);

  const { data, error, loading, reload } = useAdminQuery(
    () =>
      listAuditLogs({
        action: filters.action || undefined,
        resourceType: filters.resourceType || undefined,
        actor: filters.actor || undefined,
        result: result || undefined,
        limit: PAGE_SIZE,
        offset,
      }),
    JSON.stringify({ filters, result, offset }),
  );

  const total = data?.total ?? 0;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Audit"
        title="审计日志"
        description="治理操作全量留痕。快照已剔除正文、凭据与可直接识别个人的原始标识。"
      />

      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          setOffset(0);
          setFilters({
            action: actionInput.trim(),
            resourceType: resourceTypeInput.trim(),
            actor: actorInput.trim(),
          });
        }}
      >
        <label className="text-sm">
          <span className="text-ink">动作</span>
          <input
            className={`${inputClass} mt-1 w-48`}
            placeholder="如 user.disable"
            value={actionInput}
            onChange={(event) => setActionInput(event.target.value)}
          />
        </label>
        <label className="text-sm">
          <span className="text-ink">资源类型</span>
          <input
            className={`${inputClass} mt-1 w-40`}
            placeholder="如 user / config"
            value={resourceTypeInput}
            onChange={(event) => setResourceTypeInput(event.target.value)}
          />
        </label>
        <label className="text-sm">
          <span className="text-ink">操作者</span>
          <input
            className={`${inputClass} mt-1 w-44`}
            placeholder="账号 ID"
            value={actorInput}
            onChange={(event) => setActorInput(event.target.value)}
          />
        </label>
        <label className="text-sm">
          <span className="text-ink">结果</span>
          <select
            className={`${inputClass} mt-1 w-36`}
            value={result}
            onChange={(event) => {
              setResult(event.target.value);
              setOffset(0);
            }}
          >
            {RESULT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" className={primaryButton}>
          查询
        </button>
      </form>

      {loading && !data ? <LoadingState /> : null}
      {error ? <ErrorState error={error} onRetry={reload} /> : null}

      {data ? (
        <SectionCard
          title={`日志（共 ${total}）`}
          action={
            <div className="flex gap-2">
              <button
                type="button"
                className={secondaryButton}
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              >
                上一页
              </button>
              <button
                type="button"
                className={secondaryButton}
                disabled={offset + PAGE_SIZE >= total}
                onClick={() => setOffset(offset + PAGE_SIZE)}
              >
                下一页
              </button>
            </div>
          }
        >
          {data.items.length === 0 ? (
            <EmptyState title="暂无日志" description="调整过滤条件再试。" />
          ) : (
            <ul className="space-y-2">
              {data.items.map((log) => {
                const open = expanded === log.id;
                return (
                  <li key={log.id} className="rounded-xl border border-line bg-canvas px-3 py-2">
                    <button
                      type="button"
                      className="flex w-full flex-wrap items-center justify-between gap-2 text-left"
                      onClick={() => setExpanded(open ? null : log.id)}
                    >
                      <span className="flex flex-wrap items-center gap-2">
                        <StatusPill
                          tone={
                            log.result === "success"
                              ? "brand"
                              : log.result === "denied"
                                ? "warn"
                                : "danger"
                          }
                        >
                          {log.result}
                        </StatusPill>
                        <span className="text-sm text-ink">{log.action}</span>
                        <span className="text-xs text-muted">
                          {log.resource_type}
                          {log.resource_id ? `:${log.resource_id}` : ""}
                        </span>
                      </span>
                      <span className="text-xs text-muted">
                        {log.actor ?? "—"} · {formatTime(log.created_at)}
                      </span>
                    </button>

                    {open ? (
                      <div className="mt-3 space-y-2 border-t border-line pt-3">
                        {log.reason_code ? (
                          <p className="text-xs text-muted">原因码：{log.reason_code}</p>
                        ) : null}
                        {log.trace_id ? (
                          <p className="font-mono text-xs text-muted">trace: {log.trace_id}</p>
                        ) : null}
                        <div className="grid gap-2 lg:grid-cols-2">
                          <div>
                            <p className="text-xs text-muted">before</p>
                            <pre className="mt-1 overflow-x-auto rounded-lg bg-surface p-2 text-xs">
                              {formatJson(log.before)}
                            </pre>
                          </div>
                          <div>
                            <p className="text-xs text-muted">after</p>
                            <pre className="mt-1 overflow-x-auto rounded-lg bg-surface p-2 text-xs">
                              {formatJson(log.after)}
                            </pre>
                          </div>
                        </div>
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          )}
        </SectionCard>
      ) : null}

      <p className="text-xs text-muted">展开任意一行可查看脱敏后的前后快照。</p>
    </div>
  );
}
