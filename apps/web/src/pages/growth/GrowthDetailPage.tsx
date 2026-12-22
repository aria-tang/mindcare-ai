import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import {
  ErrorState,
  FormField,
  LoadingState,
  PageHeader,
  PermissionNotice,
  SectionCard,
  StatusPill,
  dangerButton,
  inputClass,
  isPermissionError,
  primaryButton,
  secondaryButton,
  subtleButton,
} from "../../components/states";
import {
  ACTION_STATUS_LABELS,
  GOAL_STATUS_LABELS,
  addAction,
  changeGoalStatus,
  confirmGoal,
  getGoal,
  listSuggestions,
  setActionStatus,
  type ActionStatus,
  type GrowthAction,
  type GrowthGoal,
} from "../../features/growth/api";
import { normalizeError } from "../../lib/errors";
import { formatDate, formatDateTime, formatMinutes } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

const EVENT_LABELS: Record<string, string> = {
  captured: "从对话中记录",
  created: "创建目标",
  confirmed: "用户确认",
  updated: "更新目标",
  status_changed: "状态变更",
  action_added: "新增行动项",
  action_completed: "完成行动项",
  action_skipped: "跳过行动项",
};

const ACTION_TONE: Record<ActionStatus, "brand" | "muted" | "warn" | "danger"> = {
  pending: "muted",
  in_progress: "brand",
  completed: "brand",
  skipped: "warn",
};

export function GrowthDetailPage() {
  const { goalId = "" } = useParams();
  const detail = useResource(() => getGoal(goalId), [goalId]);
  const suggestions = useResource(() => listSuggestions(goalId), [goalId]);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmAbandon, setConfirmAbandon] = useState(false);

  const [actionTitle, setActionTitle] = useState("");
  const [actionDescription, setActionDescription] = useState("");

  const goal: GrowthGoal | null = detail.data?.goal ?? null;
  const isOpen = goal?.status === "active" || goal?.status === "paused";

  const reload = async () => {
    await Promise.all([detail.reload(), suggestions.reload()]);
  };

  const run = async (task: () => Promise<unknown>, message?: string) => {
    setBusy(true);
    setError(null);
    try {
      await task();
      if (message) setNotice(message);
      await reload();
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusy(false);
    }
  };

  const onActionStatus = (action: GrowthAction, status: ActionStatus) =>
    run(() => setActionStatus(goalId, action.id, status));

  const onAddAction = async () => {
    const title = actionTitle.trim();
    if (!title) return;
    await run(async () => {
      await addAction(goalId, {
        title,
        description: actionDescription.trim() || null,
      });
      setActionTitle("");
      setActionDescription("");
    }, "已添加行动项。");
  };

  return (
    <div className="mx-auto w-full max-w-3xl px-6 py-8">
      <Link to="/growth" className="text-xs text-muted hover:text-brand">
        ← 返回目标列表
      </Link>

      {detail.loading ? <div className="mt-6"><LoadingState label="正在加载目标…" /></div> : null}
      {detail.error ? (
        isPermissionError(detail.error) ? (
          <div className="mt-6"><PermissionNotice /></div>
        ) : (
          <div className="mt-6"><ErrorState error={detail.error} onRetry={() => void detail.reload()} /></div>
        )
      ) : null}

      {goal ? (
        <>
          <PageHeader
            eyebrow="成长目标"
            title={goal.title}
            description={goal.description ?? undefined}
            actions={
              <StatusPill tone={goal.status === "active" ? "brand" : "muted"}>
                {GOAL_STATUS_LABELS[goal.status]}
              </StatusPill>
            }
          />

          {error ? (
            <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
              {error}
            </p>
          ) : null}
          {notice ? (
            <p className="mt-4 rounded-lg bg-brand-soft px-3 py-2 text-sm text-brand">{notice}</p>
          ) : null}

          <div className="mt-6 space-y-4">
            <SectionCard title="进度" hint={detail.data?.note ?? "按未跳过行动项的完成比例计算。"}>
              <div className="flex items-center gap-4">
                <div className="h-2 flex-1 rounded-full bg-canvas">
                  <div
                    className="h-2 rounded-full bg-brand"
                    style={{
                      width: `${Math.min(100, Math.max(0, goal.progress_percent))}%`,
                    }}
                  />
                </div>
                <span className="text-sm text-ink">{Math.round(goal.progress_percent)}%</span>
              </div>
              <p className="mt-2 text-xs text-muted">
                {goal.target_date ? `目标日期 ${formatDate(goal.target_date)}` : "未设置目标日期"}
                {goal.started_at ? ` · 开始于 ${formatDate(goal.started_at)}` : ""}
              </p>

              <div className="mt-4 flex flex-wrap gap-2">
                {goal.status === "draft" ? (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void run(() => confirmGoal(goalId, goal.version), "目标已确认。")}
                    className={primaryButton}
                  >
                    确认目标
                  </button>
                ) : null}
                {goal.status === "active" ? (
                  <>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void run(
                          () => changeGoalStatus(goalId, "paused", goal.version),
                          "目标已暂停。",
                        )
                      }
                      className={secondaryButton}
                    >
                      暂停
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        void run(
                          () => changeGoalStatus(goalId, "completed", goal.version),
                          "目标已标记完成。",
                        )
                      }
                      className={primaryButton}
                    >
                      标记完成
                    </button>
                  </>
                ) : null}
                {goal.status === "paused" ? (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void run(
                        () => changeGoalStatus(goalId, "active", goal.version),
                        "目标已恢复。",
                      )
                    }
                    className={primaryButton}
                  >
                    恢复进行
                  </button>
                ) : null}
                {isOpen || goal.status === "draft" ? (
                  confirmAbandon ? (
                    <>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void run(
                            () => changeGoalStatus(goalId, "abandoned", goal.version, "用户放弃"),
                            "目标已放弃。",
                          )
                        }
                        className={dangerButton}
                      >
                        确认放弃
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmAbandon(false)}
                        className={subtleButton}
                      >
                        取消
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirmAbandon(true)}
                      className={subtleButton}
                    >
                      放弃目标
                    </button>
                  )
                ) : null}
              </div>
            </SectionCard>

            <SectionCard title="行动计划" hint="行动项是具体、可完成的小步骤。">
              {detail.data?.actions.length === 0 ? (
                <p className="text-sm text-muted">还没有行动项，先添加一个最小步骤吧。</p>
              ) : (
                <ul className="space-y-3">
                  {detail.data?.actions.map((action) => (
                    <li key={action.id} className="rounded-xl border border-line px-3 py-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p className="text-sm font-medium text-ink">{action.title}</p>
                        <StatusPill tone={ACTION_TONE[action.status]}>
                          {ACTION_STATUS_LABELS[action.status]}
                        </StatusPill>
                      </div>
                      {action.description ? (
                        <p className="mt-1 text-sm text-muted">{action.description}</p>
                      ) : null}
                      {action.tool_name ? (
                        <p className="mt-1 text-xs text-muted">
                          关联练习：
                          <Link to={`/practice/${action.tool_id}`} className="text-brand underline">
                            {action.tool_name}
                          </Link>
                          {action.tool_version ? ` · 版本 ${action.tool_version}` : ""}
                        </p>
                      ) : null}
                      <div className="mt-2 flex flex-wrap gap-1">
                        {action.status !== "in_progress" ? (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void onActionStatus(action, "in_progress")}
                            className={subtleButton}
                          >
                            开始
                          </button>
                        ) : null}
                        {action.status !== "completed" ? (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void onActionStatus(action, "completed")}
                            className={subtleButton}
                          >
                            完成
                          </button>
                        ) : null}
                        {action.status !== "skipped" ? (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void onActionStatus(action, "skipped")}
                            className={subtleButton}
                          >
                            跳过
                          </button>
                        ) : null}
                        {action.completed_at ? (
                          <span className="ml-1 self-center text-xs text-muted">
                            完成于 {formatDateTime(action.completed_at)}
                          </span>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ul>
              )}

              {goal.status === "active" || goal.status === "paused" ? (
                <form
                  className="mt-4 space-y-3 border-t border-line pt-4"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void onAddAction();
                  }}
                >
                  <FormField label="新增行动项">
                    <input
                      value={actionTitle}
                      onChange={(event) => setActionTitle(event.target.value)}
                      maxLength={200}
                      required
                      className={inputClass}
                      placeholder="例如：每天下班前用 3 分钟记录今天的压力来源"
                    />
                  </FormField>
                  <FormField label="补充说明（可选）">
                    <textarea
                      value={actionDescription}
                      onChange={(event) => setActionDescription(event.target.value)}
                      rows={2}
                      maxLength={2000}
                      className={inputClass}
                    />
                  </FormField>
                  <button
                    type="submit"
                    disabled={busy || !actionTitle.trim()}
                    className={secondaryButton}
                  >
                    添加
                  </button>
                </form>
              ) : null}
            </SectionCard>

            <SectionCard
              title="工具建议"
              hint={suggestions.data?.note ?? "建议只来自已发布并审核通过的工具库。"}
            >
              {suggestions.loading ? <LoadingState /> : null}
              {suggestions.error ? (
                <ErrorState error={suggestions.error} onRetry={() => void suggestions.reload()} />
              ) : null}
              {suggestions.data && !suggestions.loading ? (
                suggestions.data.items.length === 0 ? (
                  <p className="text-sm text-muted">暂时没有匹配的工具建议。</p>
                ) : (
                  <ul className="space-y-3">
                    {suggestions.data.items.map((item) => (
                      <li
                        key={item.recommendation_id}
                        className="rounded-xl border border-line px-3 py-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <p className="text-sm font-medium text-ink">{item.tool_name ?? "练习工具"}</p>
                          <span className="text-xs text-muted">
                            {formatMinutes(item.estimated_duration_minutes)}
                          </span>
                        </div>
                        <p className="mt-1 text-xs text-muted">
                          {item.reason_text ?? item.reason_codes.join(" · ")}
                        </p>
                        <div className="mt-2 flex flex-wrap gap-1">
                          <Link to={`/practice/${item.tool_id}`} className={subtleButton}>
                            查看练习
                          </Link>
                          {goal.status === "active" || goal.status === "paused" ? (
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() =>
                                void run(
                                  () =>
                                    addAction(goalId, {
                                      title: `练习：${item.tool_name ?? "工具练习"}`,
                                      tool_id: item.tool_id,
                                    }),
                                  "已把练习加入行动计划。",
                                )
                              }
                              className={subtleButton}
                            >
                              加入行动计划
                            </button>
                          ) : null}
                        </div>
                      </li>
                    ))}
                  </ul>
                )
              ) : null}
            </SectionCard>

            <SectionCard title="复盘记录" hint="只记录目标本身的变更轨迹。">
              {detail.data?.events.length === 0 ? (
                <p className="text-sm text-muted">还没有变更记录。</p>
              ) : (
                <ol className="space-y-3">
                  {detail.data?.events.map((event) => (
                    <li key={event.id} className="flex items-start justify-between gap-3 text-sm">
                      <div>
                        <p className="text-ink">{EVENT_LABELS[event.event_type] ?? event.event_type}</p>
                        {event.reason ? (
                          <p className="mt-0.5 text-xs text-muted">{event.reason}</p>
                        ) : null}
                      </div>
                      <span className="shrink-0 text-xs text-muted">
                        {formatDateTime(event.created_at)}
                      </span>
                    </li>
                  ))}
                </ol>
              )}
            </SectionCard>
          </div>
        </>
      ) : null}
    </div>
  );
}
