import { useState } from "react";

import {
  EmptyState,
  ErrorState,
  FormField,
  LoadingState,
  PageHeader,
  PermissionNotice,
  SectionCard,
  StatusPill,
  inputClass,
  isPermissionError,
  primaryButton,
  secondaryButton,
  subtleButton,
} from "../../components/states";
import {
  NOTIFICATION_TYPE_LABELS,
  PLAN_STATUS_LABELS,
  createPlan,
  getOverview,
  getPreferences,
  listNotifications,
  listPlans,
  markAllNotificationsRead,
  markNotificationRead,
  setPlanState,
  updatePreferences,
  type CareOverview,
  type CarePreferences,
} from "../../features/care/api";
import { CONSENT_LABELS, listConsents, recordConsent } from "../../features/memory/api";
import { normalizeError, type NormalizedError } from "../../lib/errors";
import { formatDateTime } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

type PreferencesForm = Pick<
  CarePreferences,
  | "enabled"
  | "timezone"
  | "quiet_hours_start"
  | "quiet_hours_end"
  | "daily_limit"
  | "weekly_limit"
  | "min_interval_hours"
>;

function toForm(preferences: CarePreferences): PreferencesForm {
  return {
    enabled: preferences.enabled,
    timezone: preferences.timezone,
    quiet_hours_start: preferences.quiet_hours_start,
    quiet_hours_end: preferences.quiet_hours_end,
    daily_limit: preferences.daily_limit,
    weekly_limit: preferences.weekly_limit,
    min_interval_hours: preferences.min_interval_hours,
  };
}

export function CareSettingsPage() {
  const overview = useResource(() => getOverview(), []);
  const preferences = useResource(() => getPreferences(), []);
  const plans = useResource(() => listPlans(), []);
  const notifications = useResource(() => listNotifications({ limit: 10 }), []);
  const consents = useResource(() => listConsents(), []);

  const [form, setForm] = useState<PreferencesForm | null>(null);
  const [planName, setPlanName] = useState("");
  const [planTimes, setPlanTimes] = useState("09:00");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<NormalizedError | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const current = form ?? (preferences.data ? toForm(preferences.data) : null);
  const careConsent = consents.data?.find((item) => item.consent_type === "proactive_care");
  const careGranted = careConsent?.status === "granted";

  const refreshAll = async () => {
    await Promise.all([overview.reload(), preferences.reload(), plans.reload(), consents.reload()]);
  };

  const run = async (task: () => Promise<unknown>, message?: string) => {
    setBusy(true);
    setError(null);
    try {
      await task();
      if (message) setNotice(message);
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setBusy(false);
    }
  };

  const onSavePreferences = async () => {
    if (!current) return;
    await run(async () => {
      const next = await updatePreferences({
        enabled: current.enabled,
        timezone: current.timezone,
        quiet_hours_start: current.quiet_hours_start || null,
        quiet_hours_end: current.quiet_hours_end || null,
        daily_limit: current.daily_limit,
        weekly_limit: current.weekly_limit,
        min_interval_hours: current.min_interval_hours,
      });
      preferences.setData(next);
      setForm(toForm(next));
      await overview.reload();
    }, "关怀设置已保存。");
  };

  const onConsent = async (action: "grant" | "withdraw") => {
    await run(async () => {
      await recordConsent("proactive_care", action);
      await refreshAll();
    }, action === "grant" ? "已授权主动关怀。" : "已撤回主动关怀授权，提醒会立即停止。");
  };

  const onCreatePlan = async () => {
    const times = planTimes
      .split(/[,，\s]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (!planName.trim() || times.length === 0) return;
    await run(async () => {
      await createPlan({
        name: planName.trim(),
        trigger_type: "scheduled",
        times,
        timezone: current?.timezone || undefined,
      });
      setPlanName("");
      await Promise.all([plans.reload(), overview.reload()]);
    }, "已创建关怀计划。");
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-6 py-8">
      <PageHeader
        title="关怀设置"
        description="主动关怀默认关闭，只有在你授权并开启后才会按设定时间推送站内提醒。"
      />

      {notice ? (
        <p className="mt-4 rounded-lg bg-brand-soft px-3 py-2 text-sm text-brand">{notice}</p>
      ) : null}
      {error ? (
        isPermissionError(error) ? (
          <div className="mt-4">
            <PermissionNotice message={`${error.message}（请先在下方完成主动关怀授权）`} />
          </div>
        ) : (
          <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
            {error.message}
          </p>
        )
      ) : null}

      <div className="mt-6 space-y-4">
        <SectionCard title="当前状态" hint={overview.data?.note ?? "关怀提醒只在站内展示。"}>
          {overview.loading ? <LoadingState /> : null}
          {overview.error ? (
            isPermissionError(overview.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={overview.error} onRetry={() => void overview.reload()} />
            )
          ) : null}
          {overview.data ? <OverviewFacts data={overview.data} /> : null}
        </SectionCard>

        <SectionCard title="授权" hint="撤回授权会立即取消排队中的提醒。">
          {consents.loading ? <LoadingState /> : null}
          {consents.error ? (
            <ErrorState error={consents.error} onRetry={() => void consents.reload()} />
          ) : null}
          {consents.data ? (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="text-sm">
                <p className="text-ink">{CONSENT_LABELS.proactive_care}</p>
                <p className="text-xs text-muted">
                  {careGranted ? "已授权" : "未授权"} · 更新于 {formatDateTime(careConsent?.updated_at)}
                </p>
              </div>
              <button
                type="button"
                disabled={busy}
                onClick={() => void onConsent(careGranted ? "withdraw" : "grant")}
                className={careGranted ? secondaryButton : primaryButton}
              >
                {careGranted ? "撤回授权" : "授权主动关怀"}
              </button>
            </div>
          ) : null}
        </SectionCard>

        <SectionCard title="提醒偏好" hint="时间使用 24 小时制；免打扰时段内不会投递。">
          {preferences.loading ? <LoadingState /> : null}
          {preferences.error ? (
            isPermissionError(preferences.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={preferences.error} onRetry={() => void preferences.reload()} />
            )
          ) : null}
          {current ? (
            <form
              className="space-y-4"
              onSubmit={(event) => {
                event.preventDefault();
                void onSavePreferences();
              }}
            >
              <div className="flex items-center justify-between gap-3">
                <div>
                  <p className="text-sm text-ink">开启主动关怀提醒</p>
                  <p className="text-xs text-muted">关闭后不会生成新的提醒。</p>
                </div>
                <button
                  type="button"
                  aria-pressed={current.enabled}
                  onClick={() => setForm({ ...current, enabled: !current.enabled })}
                  className={
                    current.enabled
                      ? "rounded-full bg-brand px-3 py-1 text-xs text-white"
                      : "rounded-full border border-line px-3 py-1 text-xs text-muted"
                  }
                >
                  {current.enabled ? "已开启" : "已关闭"}
                </button>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <FormField label="时区">
                  <input
                    value={current.timezone}
                    onChange={(event) => setForm({ ...current, timezone: event.target.value })}
                    maxLength={64}
                    className={inputClass}
                    placeholder="Asia/Shanghai"
                  />
                </FormField>
                <FormField label="最小间隔（小时）">
                  <input
                    type="number"
                    min={0}
                    max={168}
                    value={current.min_interval_hours}
                    onChange={(event) =>
                      setForm({ ...current, min_interval_hours: Number(event.target.value) })
                    }
                    className={inputClass}
                  />
                </FormField>
                <FormField label="免打扰开始">
                  <input
                    type="time"
                    value={current.quiet_hours_start ?? ""}
                    onChange={(event) =>
                      setForm({ ...current, quiet_hours_start: event.target.value || null })
                    }
                    className={inputClass}
                  />
                </FormField>
                <FormField label="免打扰结束">
                  <input
                    type="time"
                    value={current.quiet_hours_end ?? ""}
                    onChange={(event) =>
                      setForm({ ...current, quiet_hours_end: event.target.value || null })
                    }
                    className={inputClass}
                  />
                </FormField>
                <FormField label="每日上限">
                  <input
                    type="number"
                    min={1}
                    max={20}
                    value={current.daily_limit}
                    onChange={(event) =>
                      setForm({ ...current, daily_limit: Number(event.target.value) })
                    }
                    className={inputClass}
                  />
                </FormField>
                <FormField label="每周上限">
                  <input
                    type="number"
                    min={1}
                    max={100}
                    value={current.weekly_limit}
                    onChange={(event) =>
                      setForm({ ...current, weekly_limit: Number(event.target.value) })
                    }
                    className={inputClass}
                  />
                </FormField>
              </div>

              <button type="submit" disabled={busy} className={primaryButton}>
                {busy ? "保存中…" : "保存设置"}
              </button>
            </form>
          ) : null}
        </SectionCard>

        <SectionCard title="关怀计划" hint="暂停计划会立即停止后续排期。">
          {plans.loading ? <LoadingState /> : null}
          {plans.error ? (
            <ErrorState error={plans.error} onRetry={() => void plans.reload()} />
          ) : null}
          {plans.data && !plans.loading ? (
            plans.data.length === 0 ? (
              <EmptyState title="还没有关怀计划" description="可以创建一个每日固定时间的提醒计划。" />
            ) : (
              <ul className="space-y-3">
                {plans.data.map((plan) => (
                  <li key={plan.id} className="rounded-xl border border-line px-3 py-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-sm font-medium text-ink">{plan.name}</p>
                      <StatusPill tone={plan.status === "active" ? "brand" : "muted"}>
                        {PLAN_STATUS_LABELS[plan.status]}
                      </StatusPill>
                    </div>
                    <p className="mt-1 text-xs text-muted">
                      {plan.trigger_type === "scheduled" ? "定时" : "情境"} ·{" "}
                      {JSON.stringify(plan.schedule)} · 时区 {plan.timezone}
                    </p>
                    <div className="mt-2 flex flex-wrap gap-1">
                      {plan.status === "active" ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void run(
                              async () => {
                                await setPlanState(plan.id, "pause");
                                await Promise.all([plans.reload(), overview.reload()]);
                              },
                              "计划已暂停。",
                            )
                          }
                          className={subtleButton}
                        >
                          暂停计划
                        </button>
                      ) : null}
                      {plan.status === "paused" ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void run(
                              async () => {
                                await setPlanState(plan.id, "resume");
                                await Promise.all([plans.reload(), overview.reload()]);
                              },
                              "计划已恢复。",
                            )
                          }
                          className={subtleButton}
                        >
                          恢复计划
                        </button>
                      ) : null}
                      {plan.status !== "cancelled" ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void run(
                              async () => {
                                await setPlanState(plan.id, "cancel");
                                await Promise.all([plans.reload(), overview.reload()]);
                              },
                              "计划已取消。",
                            )
                          }
                          className={subtleButton}
                        >
                          取消计划
                        </button>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )
          ) : null}

          <form
            className="mt-4 space-y-3 border-t border-line pt-4"
            onSubmit={(event) => {
              event.preventDefault();
              void onCreatePlan();
            }}
          >
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField label="计划名称">
                <input
                  value={planName}
                  onChange={(event) => setPlanName(event.target.value)}
                  maxLength={160}
                  required
                  className={inputClass}
                  placeholder="例如：晚间关怀提醒"
                />
              </FormField>
              <FormField label="提醒时间" hint="24 小时制，多个时间用逗号分隔">
                <input
                  value={planTimes}
                  onChange={(event) => setPlanTimes(event.target.value)}
                  className={inputClass}
                  placeholder="09:00, 21:00"
                />
              </FormField>
            </div>
            <button
              type="submit"
              disabled={busy || !planName.trim()}
              className={secondaryButton}
            >
              创建计划
            </button>
          </form>
        </SectionCard>

        <SectionCard
          title="历史通知"
          hint="只展示站内通知，且不含你的对话原文。"
          action={
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await markAllNotificationsRead();
                  await Promise.all([notifications.reload(), overview.reload()]);
                }, "已全部标记为已读。")
              }
              className={subtleButton}
            >
              全部已读
            </button>
          }
        >
          {notifications.loading ? <LoadingState /> : null}
          {notifications.error ? (
            <ErrorState error={notifications.error} onRetry={() => void notifications.reload()} />
          ) : null}
          {notifications.data && !notifications.loading ? (
            notifications.data.items.length === 0 ? (
              <EmptyState title="还没有通知" description="开启关怀提醒后，到点会在这里收到消息。" />
            ) : (
              <ul className="space-y-3">
                {notifications.data.items.map((item) => (
                  <li key={item.id} className="rounded-xl border border-line px-3 py-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-sm font-medium text-ink">{item.title}</p>
                      <div className="flex items-center gap-2">
                        <StatusPill tone={item.status === "unread" ? "warn" : "muted"}>
                          {NOTIFICATION_TYPE_LABELS[item.type]}
                        </StatusPill>
                        {item.status === "unread" ? (
                          <button
                            type="button"
                            onClick={() =>
                              void run(async () => {
                                await markNotificationRead(item.id);
                                await Promise.all([notifications.reload(), overview.reload()]);
                              })
                            }
                            className={subtleButton}
                          >
                            标为已读
                          </button>
                        ) : null}
                      </div>
                    </div>
                    <p className="mt-1 text-sm text-muted">{item.body}</p>
                    <p className="mt-1 text-xs text-muted">{formatDateTime(item.created_at)}</p>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>
      </div>
    </div>
  );
}

function OverviewFacts({ data }: { data: CareOverview }) {
  return (
    <dl className="grid gap-3 text-sm sm:grid-cols-2">
      <div className="flex items-center justify-between gap-3 rounded-lg bg-canvas px-3 py-2">
        <dt className="text-muted">授权</dt>
        <dd>
          {data.consent.status === "granted" ? (
            <StatusPill tone="brand">已授权</StatusPill>
          ) : (
            <StatusPill tone="warn">未授权</StatusPill>
          )}
        </dd>
      </div>
      <div className="flex items-center justify-between gap-3 rounded-lg bg-canvas px-3 py-2">
        <dt className="text-muted">提醒开关</dt>
        <dd className="text-ink">{data.preferences.enabled ? "已开启" : "已关闭"}</dd>
      </div>
      <div className="flex items-center justify-between gap-3 rounded-lg bg-canvas px-3 py-2">
        <dt className="text-muted">计划</dt>
        <dd className="text-ink">
          共 {data.plans.total} · 启用 {data.plans.active} · 暂停 {data.plans.paused}
        </dd>
      </div>
      <div className="flex items-center justify-between gap-3 rounded-lg bg-canvas px-3 py-2">
        <dt className="text-muted">下次提醒</dt>
        <dd className="text-ink">{formatDateTime(data.next_scheduled_at)}</dd>
      </div>
    </dl>
  );
}
