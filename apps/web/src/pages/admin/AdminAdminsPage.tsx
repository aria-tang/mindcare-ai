/** 后台账号：创建、改角色、停用/启用；创建与改角色均需二次确认。 */

import { useState } from "react";

import {
  ADMIN_ROLE_OPTIONS,
  createAdmin,
  disableAdmin,
  enableAdmin,
  listAdmins,
  updateAdminRole,
} from "../../features/admin/api";
import type { AdminRole } from "../../features/admin/api";
import { InlineConfirm } from "../../features/admin/InlineConfirm";
import { formatTime } from "../../features/admin/format";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import { normalizeError } from "../../lib/errors";
import {
  EmptyState,
  ErrorState,
  FormField,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusPill,
  inputClass,
  primaryButton,
  subtleButton,
} from "../../components/states";

function roleLabel(role: string): string {
  return ADMIN_ROLE_OPTIONS.find((item) => item.value === role)?.label ?? role;
}

export function AdminAdminsPage() {
  const { data, error, loading, reload } = useAdminQuery(listAdmins, "");
  const [form, setForm] = useState({
    username: "",
    display_name: "",
    role: "readonly" as AdminRole,
    password: "",
  });
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [formNotice, setFormNotice] = useState<string | null>(null);
  const [roleDraft, setRoleDraft] = useState<Record<string, AdminRole>>({});
  const [actionError, setActionError] = useState<string | null>(null);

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
        eyebrow="Admins"
        title="后台账号"
        description="按最小权限分配角色。超级管理员不可通过本页降级或停用自身。"
      />

      <SectionCard title="新建后台账号" hint="初始密码至少 10 位，首次登录后需修改">
        <form
          className="grid gap-4 sm:grid-cols-2"
          onSubmit={async (event) => {
            event.preventDefault();
            setBusy(true);
            setFormError(null);
            setFormNotice(null);
            try {
              await createAdmin({
                username: form.username.trim(),
                display_name: form.display_name.trim(),
                role: form.role,
                password: form.password,
              });
              setFormNotice(`已创建 ${form.username.trim()}`);
              setForm({ username: "", display_name: "", role: "readonly", password: "" });
              reload();
            } catch (cause) {
              setFormError(normalizeError(cause).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          <FormField label="账号">
            <input
              className={inputClass}
              value={form.username}
              minLength={3}
              maxLength={64}
              required
              onChange={(event) => setForm({ ...form, username: event.target.value })}
            />
          </FormField>
          <FormField label="显示名">
            <input
              className={inputClass}
              value={form.display_name}
              maxLength={64}
              required
              onChange={(event) => setForm({ ...form, display_name: event.target.value })}
            />
          </FormField>
          <FormField label="角色">
            <select
              className={inputClass}
              value={form.role}
              onChange={(event) => setForm({ ...form, role: event.target.value as AdminRole })}
            >
              {ADMIN_ROLE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="初始密码" hint="至少 10 位">
            <input
              className={inputClass}
              type="password"
              value={form.password}
              minLength={10}
              maxLength={128}
              required
              onChange={(event) => setForm({ ...form, password: event.target.value })}
            />
          </FormField>

          <div className="sm:col-span-2">
            {formError ? (
              <p role="alert" className="mb-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
                {formError}
              </p>
            ) : null}
            {formNotice ? (
              <p className="mb-3 rounded-lg bg-brand-soft px-3 py-2 text-sm text-brand">
                {formNotice}
              </p>
            ) : null}
            <button type="submit" className={primaryButton} disabled={busy}>
              {busy ? "创建中…" : "创建账号"}
            </button>
          </div>
        </form>
      </SectionCard>

      {loading && !data ? <LoadingState /> : null}
      {error ? <ErrorState error={error} onRetry={reload} /> : null}
      {actionError ? (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {actionError}
        </p>
      ) : null}

      {data ? (
        <SectionCard title={`账号列表（${data.items.length}）`}>
          {data.items.length === 0 ? (
            <EmptyState title="暂无后台账号" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="text-xs text-muted">
                  <tr className="border-b border-line">
                    <th className="py-2 pr-3 font-normal">账号</th>
                    <th className="py-2 pr-3 font-normal">角色</th>
                    <th className="py-2 pr-3 font-normal">状态</th>
                    <th className="py-2 pr-3 font-normal">最近登录</th>
                    <th className="py-2 pr-3 font-normal">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((admin) => {
                    const draftRole = roleDraft[admin.id] ?? (admin.role as AdminRole);
                    const roleChanged = draftRole !== admin.role;
                    return (
                      <tr key={admin.id} className="border-b border-line last:border-b-0">
                        <td className="py-3 pr-3">
                          <p className="text-ink">{admin.display_name}</p>
                          <p className="font-mono text-xs text-muted">{admin.username}</p>
                        </td>
                        <td className="py-3 pr-3">
                          <select
                            className={`${inputClass} w-40`}
                            value={draftRole}
                            onChange={(event) =>
                              setRoleDraft({
                                ...roleDraft,
                                [admin.id]: event.target.value as AdminRole,
                              })
                            }
                          >
                            {ADMIN_ROLE_OPTIONS.map((option) => (
                              <option key={option.value} value={option.value}>
                                {option.label}
                              </option>
                            ))}
                          </select>
                          <p className="mt-1 text-xs text-muted">当前：{roleLabel(admin.role)}</p>
                        </td>
                        <td className="py-3 pr-3">
                          <StatusPill tone={admin.status === "active" ? "brand" : "warn"}>
                            {admin.status}
                          </StatusPill>
                          {admin.must_change_password ? (
                            <p className="mt-1 text-xs text-amber-700">待改初始密码</p>
                          ) : null}
                        </td>
                        <td className="py-3 pr-3 text-xs text-muted">
                          {formatTime(admin.last_login_at)}
                        </td>
                        <td className="py-3 pr-3">
                          <div className="flex flex-wrap items-center gap-2">
                            <InlineConfirm
                              label="应用角色"
                              confirmLabel="确认变更"
                              description={`改为 ${roleLabel(draftRole)}`}
                              disabled={!roleChanged}
                              onConfirm={async () => {
                                await updateAdminRole(admin.id, draftRole);
                                setRoleDraft({ ...roleDraft, [admin.id]: draftRole });
                                reload();
                              }}
                            />
                            {admin.status === "active" ? (
                              <InlineConfirm
                                label="停用"
                                confirmLabel="确认停用"
                                description="该账号将立即失去后台访问"
                                onConfirm={async () => {
                                  await disableAdmin(admin.id);
                                  reload();
                                }}
                              />
                            ) : (
                              <button
                                type="button"
                                className={subtleButton}
                                onClick={() => {
                                  void runAction(() => enableAdmin(admin.id));
                                }}
                              >
                                启用
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </SectionCard>
      ) : null}
    </div>
  );
}
