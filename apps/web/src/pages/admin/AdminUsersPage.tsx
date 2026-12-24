/** 用户管理：检索、查看元数据与统计、停用/启用（停用需二次确认）。 */

import { useState } from "react";

import { disableUser, enableUser, getUser, listUsers } from "../../features/admin/api";
import type { AdminUserDetail } from "../../features/admin/api";
import { InlineConfirm } from "../../features/admin/InlineConfirm";
import { formatTime } from "../../features/admin/format";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import { normalizeError } from "../../lib/errors";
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
  subtleButton,
} from "../../components/states";

const PAGE_SIZE = 20;

const STATUS_OPTIONS = [
  { value: "", label: "全部状态" },
  { value: "active", label: "启用" },
  { value: "suspended", label: "停用" },
  { value: "deleted", label: "已删除" },
];

function statusTone(status: string): "brand" | "warn" | "danger" | "muted" {
  if (status === "active") return "brand";
  if (status === "suspended") return "warn";
  if (status === "deleted") return "danger";
  return "muted";
}

export function AdminUsersPage() {
  const [qInput, setQInput] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<AdminUserDetail | null>(null);
  const [detailBusy, setDetailBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const { data, error, loading, reload } = useAdminQuery(
    () =>
      listUsers({
        q: q || undefined,
        status: status || undefined,
        limit: PAGE_SIZE,
        offset,
      }),
    JSON.stringify({ q, status, offset }),
  );

  async function toggleDetail(userId: string) {
    if (detail?.user.id === userId) {
      setDetail(null);
      return;
    }
    setDetailBusy(userId);
    try {
      setDetail(await getUser(userId));
    } finally {
      setDetailBusy(null);
    }
  }

  const total = data?.total ?? 0;

  async function runAction(task: () => Promise<unknown>) {
    setActionError(null);
    try {
      await task();
      reload();
    } catch (cause) {
      setActionError(normalizeError(cause).message);
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Users"
        title="用户管理"
        description="列表只返回脱敏登录标识与元数据；停用会同时撤销该用户全部会话。"
      />

      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          setOffset(0);
          setQ(qInput.trim());
        }}
      >
        <label className="text-sm">
          <span className="text-ink">关键词</span>
          <input
            className={`${inputClass} mt-1 w-56`}
            placeholder="昵称或登录标识"
            value={qInput}
            onChange={(event) => setQInput(event.target.value)}
          />
        </label>
        <label className="text-sm">
          <span className="text-ink">状态</span>
          <select
            className={`${inputClass} mt-1 w-40`}
            value={status}
            onChange={(event) => {
              setStatus(event.target.value);
              setOffset(0);
            }}
          >
            {STATUS_OPTIONS.map((option) => (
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
      {actionError ? (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {actionError}
        </p>
      ) : null}

      {data ? (
        <SectionCard
          title={`用户列表（共 ${total}）`}
          hint={`当前第 ${Math.floor(offset / PAGE_SIZE) + 1} 页`}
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
            <EmptyState title="没有匹配的用户" description="换个关键词或状态再试。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="text-xs text-muted">
                  <tr className="border-b border-line">
                    <th className="py-2 pr-3 font-normal">用户</th>
                    <th className="py-2 pr-3 font-normal">状态</th>
                    <th className="py-2 pr-3 font-normal">登录标识</th>
                    <th className="py-2 pr-3 font-normal">最近活跃</th>
                    <th className="py-2 pr-3 font-normal">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((user) => (
                    <tr key={user.id} className="border-b border-line last:border-b-0">
                      <td className="py-3 pr-3">
                        <p className="text-ink">{user.nickname ?? "未设置昵称"}</p>
                        <p className="font-mono text-xs text-muted">{user.id}</p>
                      </td>
                      <td className="py-3 pr-3">
                        <StatusPill tone={statusTone(user.status)}>{user.status}</StatusPill>
                      </td>
                      <td className="py-3 pr-3 text-xs text-muted">
                        {user.identities.length === 0
                          ? "—"
                          : user.identities
                              .map((identity) => `${identity.identity_type}:${identity.identifier}`)
                              .join(" / ")}
                      </td>
                      <td className="py-3 pr-3 text-xs text-muted">
                        {formatTime(user.last_active_at)}
                      </td>
                      <td className="py-3 pr-3">
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            className={subtleButton}
                            disabled={detailBusy === user.id}
                            onClick={() => {
                              void toggleDetail(user.id);
                            }}
                          >
                            {detail?.user.id === user.id ? "收起" : "详情"}
                          </button>
                          {user.status === "active" ? (
                            <InlineConfirm
                              label="停用"
                              confirmLabel="确认停用"
                              description="将撤销其全部会话"
                              onConfirm={async () => {
                                await disableUser(user.id);
                                reload();
                              }}
                            />
                          ) : (
                            <button
                              type="button"
                              className={subtleButton}
                              onClick={() => {
                                void runAction(() => enableUser(user.id));
                              }}
                            >
                              启用
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </SectionCard>
      ) : null}

      {detail ? (
        <SectionCard
          title={`用户详情 · ${detail.user.nickname ?? detail.user.id}`}
          hint="统计为累计计数，不含任何记忆或消息正文"
          action={
            <button type="button" className={subtleButton} onClick={() => setDetail(null)}>
              关闭
            </button>
          }
        >
          <div className="grid gap-4 sm:grid-cols-3">
            {Object.entries(detail.stats).map(([key, value]) => (
              <div key={key} className="rounded-xl border border-line bg-canvas p-3">
                <p className="text-xs text-muted">{key}</p>
                <p className="mt-1 text-lg font-semibold">{value}</p>
              </div>
            ))}
          </div>
          <dl className="mt-4 grid gap-2 text-xs text-muted sm:grid-cols-2">
            <div>
              <dt className="inline">注册时间：</dt>
              <dd className="inline text-ink">{formatTime(detail.user.created_at)}</dd>
            </div>
            <div>
              <dt className="inline">最近活跃：</dt>
              <dd className="inline text-ink">{formatTime(detail.user.last_active_at)}</dd>
            </div>
          </dl>
        </SectionCard>
      ) : null}
    </div>
  );
}
