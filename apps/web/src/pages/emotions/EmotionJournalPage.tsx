import { useCallback, useMemo, useState } from "react";

import {
  EmptyState,
  ErrorState,
  FormField,
  LoadingState,
  Notice,
  PageHeader,
  PermissionNotice,
  SectionCard,
  StatusPill,
  dangerButton,
  inputClass,
  isPermissionError,
  pageContainer,
  primaryButton,
  secondaryButton,
  subtleButton,
} from "../../components/states";
import {
  EMOTION_TAGS,
  confirmRecord,
  createRecord,
  deleteRecord,
  getTrends,
  listCandidates,
  listRecords,
  rejectRecord,
  updateRecord,
  type EmotionRecord,
} from "../../features/emotions/api";
import { listConsents, recordConsent } from "../../features/memory/api";
import { formatDateTime, toDateTimeLocal } from "../../lib/format";
import { normalizeError } from "../../lib/errors";
import { useResource } from "../../lib/use-resource";

const MOOD_LABELS: Record<number, string> = {
  1: "很低落",
  2: "有点低落",
  3: "一般",
  4: "还不错",
  5: "很好",
};

const MOOD_SCORES = [1, 2, 3, 4, 5];

type Draft = {
  mood_score: number;
  energy_score: number | null;
  emotion_tags: string[];
  summary: string;
  occurred_at: string;
};

function emptyDraft(): Draft {
  return {
    mood_score: 3,
    energy_score: null,
    emotion_tags: [],
    summary: "",
    occurred_at: toDateTimeLocal(),
  };
}

function toDraft(record: EmotionRecord): Draft {
  const occurred = new Date(record.occurred_at);
  return {
    mood_score: record.mood_score,
    energy_score: record.energy_score,
    emotion_tags: record.emotion_tags,
    summary: record.summary,
    occurred_at: Number.isNaN(occurred.getTime()) ? toDateTimeLocal() : toDateTimeLocal(occurred),
  };
}

/** 心情选择用五档按钮表达，避免下拉框带来的「填表感」。 */
function MoodScale({
  value,
  onChange,
}: {
  value: number;
  onChange: (next: number) => void;
}) {
  return (
    <div>
      <span className="text-sm text-ink">此刻心情</span>
      <span className="ml-2 text-xs text-muted">1 很低落 → 5 很好</span>
      <div className="mt-1.5 grid grid-cols-5 gap-1.5" role="group" aria-label="此刻心情">
        {MOOD_SCORES.map((score) => {
          const active = value === score;
          return (
            <button
              key={score}
              type="button"
              aria-pressed={active}
              onClick={() => onChange(score)}
              className={[
                "flex flex-col items-center gap-1 rounded-xl border px-1 py-2 text-xs transition-colors",
                active
                  ? "border-brand bg-brand-soft font-medium text-brand-strong"
                  : "border-line bg-surface text-muted hover:border-brand/50 hover:text-ink",
              ].join(" ")}
            >
              <span className="text-sm font-semibold tabular-nums">{score}</span>
              <span className="leading-tight">{MOOD_LABELS[score]}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function RecordForm({
  value,
  onChange,
  onSubmit,
  onCancel,
  submitting,
  submitLabel,
}: {
  value: Draft;
  onChange: (next: Draft) => void;
  onSubmit: () => void;
  onCancel?: () => void;
  submitting: boolean;
  submitLabel: string;
}) {
  const toggleTag = (tag: string) => {
    const exists = value.emotion_tags.includes(tag);
    const next = exists
      ? value.emotion_tags.filter((item) => item !== tag)
      : [...value.emotion_tags, tag].slice(0, 5);
    onChange({ ...value, emotion_tags: next });
  };

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
      className="space-y-4"
    >
      <MoodScale value={value.mood_score} onChange={(next) => onChange({ ...value, mood_score: next })} />

      <FormField label="精力" hint="可不填">
        <select
          value={value.energy_score ?? ""}
          onChange={(event) =>
            onChange({
              ...value,
              energy_score: event.target.value === "" ? null : Number(event.target.value),
            })
          }
          className={inputClass}
        >
          <option value="">不记录</option>
          {MOOD_SCORES.map((score) => (
            <option key={score} value={score}>
              {score}
            </option>
          ))}
        </select>
      </FormField>

      <FormField label="情绪标签" hint="最多 5 个">
        <div className="flex flex-wrap gap-2">
          {EMOTION_TAGS.map((tag) => {
            const active = value.emotion_tags.includes(tag);
            return (
              <button
                key={tag}
                type="button"
                aria-pressed={active}
                onClick={() => toggleTag(tag)}
                className={
                  active
                    ? "rounded-full bg-brand-soft px-3 py-1 text-xs font-medium text-brand-strong ring-1 ring-brand/40"
                    : "rounded-full border border-line px-3 py-1 text-xs text-muted transition-colors hover:border-brand/50 hover:text-ink"
                }
              >
                {tag}
              </button>
            );
          })}
        </div>
      </FormField>

      <FormField label="发生了什么" hint="一句话概括情境就够">
        <textarea
          value={value.summary}
          onChange={(event) => onChange({ ...value, summary: event.target.value })}
          rows={3}
          maxLength={500}
          required
          className={inputClass}
          placeholder="例如：下午开会时被临时加任务，感觉有点撑不住。"
        />
      </FormField>

      <FormField label="发生时间">
        <input
          type="datetime-local"
          value={value.occurred_at}
          onChange={(event) => onChange({ ...value, occurred_at: event.target.value })}
          className={inputClass}
        />
      </FormField>

      <div className="flex items-center gap-2">
        <button type="submit" disabled={submitting || !value.summary.trim()} className={primaryButton}>
          {submitting ? "保存中…" : submitLabel}
        </button>
        {onCancel ? (
          <button type="button" onClick={onCancel} className={secondaryButton}>
            取消
          </button>
        ) : null}
      </div>
    </form>
  );
}

export function EmotionJournalPage() {
  const records = useResource(() => listRecords({ limit: 50 }), []);
  const candidates = useResource(() => listCandidates(), []);
  const trend = useResource(() => getTrends(30), []);
  // 授权状态以服务端为准：情绪记录写入需要「敏感数据处理」授权，
  // 与「我的记忆」中的长期/敏感记忆授权互相独立。
  const consents = useResource(() => listConsents(), []);

  const [granting, setGranting] = useState(false);
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [editing, setEditing] = useState<{ id: string; version: number } | null>(null);
  const [editDraft, setEditDraft] = useState<Draft>(emptyDraft);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const refreshAll = useCallback(async () => {
    await Promise.all([records.reload(), candidates.reload(), trend.reload()]);
  }, [records, candidates, trend]);

  const sensitiveConsentGranted =
    consents.data?.find((item) => item.consent_type === "sensitive_data_processing")?.status ===
    "granted";

  const onGrantSensitiveConsent = async () => {
    setGranting(true);
    setActionError(null);
    try {
      await recordConsent("sensitive_data_processing", "grant");
      await consents.reload();
      setNotice("已授予敏感数据处理授权，现在可以保存情绪记录。");
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setGranting(false);
    }
  };

  const onCreate = async () => {
    setSubmitting(true);
    setActionError(null);
    try {
      // 用户点击保存即为确认写入（后端要求 confirmed=true）
      await createRecord({
        mood_score: draft.mood_score,
        energy_score: draft.energy_score,
        emotion_tags: draft.emotion_tags,
        summary: draft.summary.trim(),
        occurred_at: draft.occurred_at ? new Date(draft.occurred_at).toISOString() : null,
      });
      setDraft(emptyDraft());
      setNotice("已保存到情绪日记。");
      await refreshAll();
    } catch (err) {
      const normalized = normalizeError(err);
      setActionError(normalized.message);
      if (normalized.code === "emotion_consent_required") {
        void consents.reload();
      }
    } finally {
      setSubmitting(false);
    }
  };

  const onUpdate = async () => {
    if (!editing) return;
    setSubmitting(true);
    setActionError(null);
    try {
      await updateRecord(editing.id, {
        mood_score: editDraft.mood_score,
        energy_score: editDraft.energy_score,
        emotion_tags: editDraft.emotion_tags,
        summary: editDraft.summary.trim(),
        occurred_at: editDraft.occurred_at ? new Date(editDraft.occurred_at).toISOString() : null,
        expected_version: editing.version,
      });
      setEditing(null);
      setNotice("已更新这条记录。");
      await refreshAll();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setSubmitting(false);
    }
  };

  const onDelete = async (record: EmotionRecord) => {
    setBusyId(record.id);
    setActionError(null);
    try {
      await deleteRecord(record.id);
      setConfirmingDelete(null);
      setNotice("已删除这条记录。");
      await refreshAll();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusyId(null);
    }
  };

  const onCandidate = async (record: EmotionRecord, action: "confirm" | "reject") => {
    setBusyId(record.id);
    setActionError(null);
    try {
      if (action === "confirm") {
        await confirmRecord(record.id, record.version);
        setNotice("已确认这条情绪候选，并纳入历史与趋势。");
      } else {
        await rejectRecord(record.id, undefined, record.version);
        setNotice("已忽略这条候选。");
      }
      await refreshAll();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusyId(null);
    }
  };

  const distribution = useMemo(() => {
    const source = trend.data?.distribution ?? {};
    return MOOD_SCORES.map((score) => ({ score, count: source[String(score)] ?? 0 }));
  }, [trend.data]);

  const maxCount = Math.max(1, ...distribution.map((item) => item.count));

  return (
    <div className={pageContainer}>
      <PageHeader
        title="情绪日记"
        description="记录当下，只用于你自己回看。趋势只是自评统计，不构成任何诊断或疗效结论。"
      />

      {notice ? (
        <div className="mt-4">
          <Notice tone="success">{notice}</Notice>
        </div>
      ) : null}
      {actionError ? (
        <div className="mt-4">
          <Notice tone="error">{actionError}</Notice>
        </div>
      ) : null}

      {consents.data && !sensitiveConsentGranted ? (
        <div className="mt-4">
          <Notice
            tone="warning"
            action={
              <button
                type="button"
                disabled={granting}
                onClick={() => void onGrantSensitiveConsent()}
                className={primaryButton}
              >
                {granting ? "授权中…" : "授予敏感数据处理授权"}
              </button>
            }
          >
            <span className="block font-medium">保存情绪记录前需要「敏感数据处理」授权</span>
            <span className="mt-1 block text-xs leading-relaxed">
              「我的记忆」中的长期记忆 / 敏感记忆授权不覆盖情绪记录。此处授权仅用于写入你的情绪日记，
              可随时在「我的记忆 → 授权管理」中撤回。
            </span>
          </Notice>
        </div>
      ) : null}

      <div className="mt-6 grid gap-4 lg:grid-cols-2">
        <SectionCard title="新增记录" hint="保存即表示你确认这条记录可以写入。">
          <RecordForm
            value={draft}
            onChange={setDraft}
            onSubmit={() => void onCreate()}
            submitting={submitting}
            submitLabel="保存记录"
          />
        </SectionCard>

        <SectionCard title="近 30 天趋势" hint={trend.data?.note ?? "仅统计你已确认的记录。"}>
          {trend.loading ? <LoadingState rows={2} /> : null}
          {trend.error ? (
            isPermissionError(trend.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={trend.error} onRetry={() => void trend.reload()} />
            )
          ) : null}
          {trend.data ? (
            trend.data.sample_size === 0 ? (
              <EmptyState title="近 30 天还没有已确认记录" description="确认后的记录才会进入趋势统计。" />
            ) : (
              <div className="space-y-4">
                <div className="grid grid-cols-3 gap-2 text-center">
                  <div className="rounded-xl bg-canvas px-2 py-2.5">
                    <p className="text-xs text-muted">样本量</p>
                    <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                      {trend.data.sample_size}
                    </p>
                  </div>
                  <div className="rounded-xl bg-canvas px-2 py-2.5">
                    <p className="text-xs text-muted">平均心情</p>
                    <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                      {trend.data.average_mood?.toFixed(1) ?? "—"}
                    </p>
                  </div>
                  <div className="rounded-xl bg-canvas px-2 py-2.5">
                    <p className="text-xs text-muted">平均精力</p>
                    <p className="mt-1 text-lg font-semibold tabular-nums text-ink">
                      {trend.data.average_energy?.toFixed(1) ?? "—"}
                    </p>
                  </div>
                </div>
                <div className="space-y-2">
                  {distribution.map((item) => (
                    <div key={item.score} className="flex items-center gap-3 text-xs">
                      <span className="w-20 shrink-0 text-muted">
                        {item.score} · {MOOD_LABELS[item.score]}
                      </span>
                      <div className="h-2 flex-1 overflow-hidden rounded-full bg-line">
                        <div
                          className="h-full rounded-full bg-brand"
                          style={{ width: `${(item.count / maxCount) * 100}%` }}
                        />
                      </div>
                      <span className="w-6 text-right tabular-nums text-muted">{item.count}</span>
                    </div>
                  ))}
                </div>
                {trend.data.top_tags.length > 0 ? (
                  <div className="flex flex-wrap gap-2">
                    {trend.data.top_tags.map((item) => (
                      <StatusPill key={item.tag}>
                        {item.tag} × {item.count}
                      </StatusPill>
                    ))}
                  </div>
                ) : null}
              </div>
            )
          ) : null}
        </SectionCard>
      </div>

      {candidates.data && candidates.data.items.length > 0 ? (
        <div className="mt-4">
          <SectionCard
            title="待确认的候选"
            hint={candidates.data.note || "对话生成的情绪候选，确认后才会进入历史。"}
            tone="brand"
          >
            <ul className="space-y-3">
              {candidates.data.items.map((item) => (
                <li key={item.id} className="rounded-xl bg-surface px-3 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-sm text-ink">
                      心情 {item.mood_score}/5 · {item.emotion_tags.join(" / ") || "无标签"}
                    </p>
                    <span className="text-xs text-muted">{formatDateTime(item.occurred_at)}</span>
                  </div>
                  <p className="mt-1 text-sm leading-relaxed text-muted">{item.summary}</p>
                  <div className="mt-3 flex gap-2">
                    <button
                      type="button"
                      disabled={busyId === item.id}
                      onClick={() => void onCandidate(item, "confirm")}
                      className={primaryButton}
                    >
                      确认保存
                    </button>
                    <button
                      type="button"
                      disabled={busyId === item.id}
                      onClick={() => void onCandidate(item, "reject")}
                      className={secondaryButton}
                    >
                      不保存
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </SectionCard>
        </div>
      ) : null}

      <div className="mt-4">
        <SectionCard title="历史记录" hint="仅显示已确认的记录。">
          {records.loading ? <LoadingState rows={4} /> : null}
          {records.error ? (
            isPermissionError(records.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={records.error} onRetry={() => void records.reload()} />
            )
          ) : null}
          {records.data && !records.loading ? (
            records.data.items.length === 0 ? (
              <EmptyState title="还没有记录" description="从上方表单写下第一条吧。" />
            ) : (
              <ul className="divide-y divide-line">
                {records.data.items.map((item) => (
                  <li key={item.id} className="py-3 first:pt-0 last:pb-0">
                    {editing?.id === item.id ? (
                      <RecordForm
                        value={editDraft}
                        onChange={setEditDraft}
                        onSubmit={() => void onUpdate()}
                        onCancel={() => setEditing(null)}
                        submitting={submitting}
                        submitLabel="保存修改"
                      />
                    ) : (
                      <>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <p className="text-sm font-medium text-ink">
                            心情 {item.mood_score}/5
                            {item.energy_score ? ` · 精力 ${item.energy_score}/5` : ""}
                          </p>
                          <span className="text-xs text-muted">{formatDateTime(item.occurred_at)}</span>
                        </div>
                        <p className="mt-1 text-sm leading-relaxed text-muted">{item.summary}</p>
                        <div className="mt-2.5 flex flex-wrap items-center gap-2">
                          {item.emotion_tags.map((tag) => (
                            <StatusPill key={tag}>{tag}</StatusPill>
                          ))}
                          <span className="ml-auto flex gap-1">
                            <button
                              type="button"
                              onClick={() => {
                                setEditing({ id: item.id, version: item.version });
                                setEditDraft(toDraft(item));
                              }}
                              className={subtleButton}
                            >
                              编辑
                            </button>
                            {confirmingDelete === item.id ? (
                              <>
                                <button
                                  type="button"
                                  disabled={busyId === item.id}
                                  onClick={() => void onDelete(item)}
                                  className={dangerButton}
                                >
                                  确认删除
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setConfirmingDelete(null)}
                                  className={subtleButton}
                                >
                                  取消
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                onClick={() => setConfirmingDelete(item.id)}
                                className={subtleButton}
                              >
                                删除
                              </button>
                            )}
                          </span>
                        </div>
                      </>
                    )}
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
