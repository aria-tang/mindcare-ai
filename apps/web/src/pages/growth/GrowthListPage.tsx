import { useState } from "react";
import { Link } from "react-router-dom";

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
  GOAL_STATUS_LABELS,
  changeGoalStatus,
  confirmGoal,
  createGoal,
  listCandidates,
  listGoals,
  type GoalStatus,
  type GrowthGoal,
} from "../../features/growth/api";
import { normalizeError } from "../../lib/errors";
import { formatDate } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

const FILTERS: { key: GoalStatus | "all"; label: string }[] = [
  { key: "active", label: "进行中" },
  { key: "paused", label: "已暂停" },
  { key: "completed", label: "已完成" },
  { key: "all", label: "全部" },
];

export function GrowthListPage() {
  const [filter, setFilter] = useState<GoalStatus | "all">("active");
  const goals = useResource(
    () => listGoals({ status: filter === "all" ? undefined : filter, limit: 50 }),
    [filter],
  );
  const candidates = useResource(() => listCandidates(), []);

  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [targetDate, setTargetDate] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onCreate = async () => {
    setSubmitting(true);
    setError(null);
    try {
      await createGoal({
        title: title.trim(),
        description: description.trim() || null,
        target_date: targetDate || null,
      });
      setTitle("");
      setDescription("");
      setTargetDate("");
      setNotice("目标已创建。可以继续在详情页添加行动计划。");
      await goals.reload();
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setSubmitting(false);
    }
  };

  const onCandidate = async (goal: GrowthGoal, action: "confirm" | "abandon") => {
    setBusyId(goal.id);
    setError(null);
    try {
      if (action === "confirm") {
        await confirmGoal(goal.id, goal.version);
        setNotice("已确认目标，转为进行中。");
      } else {
        await changeGoalStatus(goal.id, "abandoned", goal.version, "用户放弃候选目标");
        setNotice("已放弃该候选目标。");
      }
      await Promise.all([goals.reload(), candidates.reload()]);
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-6 py-8">
      <PageHeader
        title="成长目标"
        description="把想改变的事拆成可以完成的小行动。进度只是行动完成比例，不是效果评价。"
      />

      {notice ? (
        <p className="mt-4 rounded-lg bg-brand-soft px-3 py-2 text-sm text-brand">{notice}</p>
      ) : null}
      {error ? (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </p>
      ) : null}

      <div className="mt-6 grid gap-4 lg:grid-cols-2">
        <SectionCard title="创建目标" hint="创建即表示你确认这个目标可以写入。">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void onCreate();
            }}
            className="space-y-4"
          >
            <FormField label="目标">
              <input
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                required
                maxLength={200}
                className={inputClass}
                placeholder="例如：两周内建立更稳定的工作节奏"
              />
            </FormField>
            <FormField label="为什么想做（可选）">
              <textarea
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                rows={3}
                maxLength={2000}
                className={inputClass}
                placeholder="写给自己看的一句话。"
              />
            </FormField>
            <FormField label="目标日期（可选）">
              <input
                type="date"
                value={targetDate}
                onChange={(event) => setTargetDate(event.target.value)}
                className={inputClass}
              />
            </FormField>
            <button
              type="submit"
              disabled={submitting || !title.trim()}
              className={primaryButton}
            >
              {submitting ? "创建中…" : "创建目标"}
            </button>
          </form>
        </SectionCard>

        <SectionCard
          title="列表"
          hint="默认只显示进行中的目标。"
          action={
            <div className="flex flex-wrap gap-1">
              {FILTERS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => setFilter(item.key)}
                  className={
                    filter === item.key
                      ? "rounded-full bg-brand px-3 py-1 text-xs text-white"
                      : "rounded-full border border-line px-3 py-1 text-xs text-muted hover:text-ink"
                  }
                >
                  {item.label}
                </button>
              ))}
            </div>
          }
        >
          {goals.loading ? <LoadingState /> : null}
          {goals.error ? (
            isPermissionError(goals.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={goals.error} onRetry={() => void goals.reload()} />
            )
          ) : null}
          {goals.data && !goals.loading ? (
            goals.data.items.length === 0 ? (
              <EmptyState
                title="这个分类下还没有目标"
                description="可以在左侧创建，或从对话产生的候选中确认一个。"
              />
            ) : (
              <ul className="space-y-3">
                {goals.data.items.map((goal) => (
                  <li key={goal.id} className="rounded-xl border border-line px-3 py-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <Link
                        to={`/growth/${goal.id}`}
                        className="truncate text-sm font-medium text-ink hover:text-brand"
                      >
                        {goal.title}
                      </Link>
                      <StatusPill
                        tone={
                          goal.status === "active"
                            ? "brand"
                            : goal.status === "abandoned"
                              ? "danger"
                              : "muted"
                        }
                      >
                        {GOAL_STATUS_LABELS[goal.status]}
                      </StatusPill>
                    </div>
                    <div className="mt-2 h-1.5 w-full rounded-full bg-canvas">
                      <div
                        className="h-1.5 rounded-full bg-brand"
                        style={{
                          width: `${Math.min(100, Math.max(0, goal.progress_percent))}%`,
                        }}
                      />
                    </div>
                    <p className="mt-1 text-xs text-muted">
                      {Math.round(goal.progress_percent)}%
                      {goal.target_date ? ` · 目标日期 ${formatDate(goal.target_date)}` : ""}
                    </p>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>
      </div>

      {candidates.data && candidates.data.items.length > 0 ? (
        <div className="mt-4">
          <SectionCard
            title="待确认的目标候选"
            hint={candidates.data.note || "对话产生的目标先作为草稿，确认后才会计入进行中。"}
          >
            <ul className="space-y-3">
              {candidates.data.items.map((goal) => (
                <li key={goal.id} className="rounded-xl border border-line px-3 py-3">
                  <p className="text-sm font-medium text-ink">{goal.title}</p>
                  {goal.description ? (
                    <p className="mt-1 text-sm text-muted">{goal.description}</p>
                  ) : null}
                  <div className="mt-3 flex gap-2">
                    <button
                      type="button"
                      disabled={busyId === goal.id}
                      onClick={() => void onCandidate(goal, "confirm")}
                      className={primaryButton}
                    >
                      确认目标
                    </button>
                    <button
                      type="button"
                      disabled={busyId === goal.id}
                      onClick={() => void onCandidate(goal, "abandon")}
                      className={secondaryButton}
                    >
                      不保存
                    </button>
                    <Link to={`/growth/${goal.id}`} className={subtleButton}>
                      查看详情
                    </Link>
                  </div>
                </li>
              ))}
            </ul>
          </SectionCard>
        </div>
      ) : null}
    </div>
  );
}
