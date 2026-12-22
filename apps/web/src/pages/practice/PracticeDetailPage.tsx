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
  SESSION_STATUS_LABELS,
  applySessionAction,
  createSession,
  getTool,
  submitFeedback,
  type PracticeFeedback,
  type PracticeSession,
} from "../../features/practice/api";
import { normalizeError } from "../../lib/errors";
import { formatMinutes } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

const SCORE_OPTIONS = [1, 2, 3, 4, 5];

function ScoreSelect({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number | null;
  onChange: (next: number | null) => void;
}) {
  return (
    <FormField label={label}>
      <select
        value={value ?? ""}
        onChange={(event) => onChange(event.target.value === "" ? null : Number(event.target.value))}
        className={inputClass}
      >
        <option value="">不填</option>
        {SCORE_OPTIONS.map((score) => (
          <option key={score} value={score}>
            {score}
          </option>
        ))}
      </select>
    </FormField>
  );
}

export function PracticeDetailPage() {
  const { toolId = "" } = useParams();
  const detail = useResource(() => getTool(toolId), [toolId]);

  const [session, setSession] = useState<PracticeSession | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmAbandon, setConfirmAbandon] = useState(false);
  const [feedbackSaved, setFeedbackSaved] = useState<PracticeFeedback | null>(null);

  const [usefulness, setUsefulness] = useState<number | null>(null);
  const [difficulty, setDifficulty] = useState<number | null>(null);
  const [moodBefore, setMoodBefore] = useState<number | null>(null);
  const [moodAfter, setMoodAfter] = useState<number | null>(null);
  const [feedbackText, setFeedbackText] = useState("");
  const [wouldRepeat, setWouldRepeat] = useState<boolean | null>(null);

  const run = async (task: () => Promise<PracticeSession>) => {
    setBusy(true);
    setError(null);
    try {
      setSession(await task());
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusy(false);
    }
  };

  const onStartNew = async () => {
    if (!detail.data) return;
    const version = detail.data.versions[0];
    setBusy(true);
    setError(null);
    setNotice(null);
    setFeedbackSaved(null);
    try {
      // 用户点击开始即确认创建会话（后端要求 confirmed=true），随后进入进行中。
      const created = await createSession({
        tool_id: detail.data.tool.id,
        tool_version_id: version?.id ?? null,
      });
      setSession(await applySessionAction(created.id, "start"));
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusy(false);
    }
  };

  const onFeedback = async () => {
    if (!session) return;
    setBusy(true);
    setError(null);
    try {
      const saved = await submitFeedback(session.id, {
        usefulness_score: usefulness,
        difficulty_score: difficulty,
        mood_before: moodBefore,
        mood_after: moodAfter,
        feedback_text: feedbackText.trim() || null,
        would_repeat: wouldRepeat,
      });
      setFeedbackSaved(saved);
      setNotice("感谢反馈，已记录这次练习的自评。");
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusy(false);
    }
  };

  const status = session?.status;

  return (
    <div className="mx-auto w-full max-w-3xl px-6 py-8">
      <Link to="/practice" className="text-xs text-muted hover:text-brand">
        ← 返回练习中心
      </Link>

      {detail.loading ? <div className="mt-6"><LoadingState label="正在加载练习详情…" /></div> : null}
      {detail.error ? (
        isPermissionError(detail.error) ? (
          <div className="mt-6"><PermissionNotice /></div>
        ) : (
          <div className="mt-6"><ErrorState error={detail.error} onRetry={() => void detail.reload()} /></div>
        )
      ) : null}

      {detail.data ? (
        <>
          <PageHeader
            eyebrow="自助练习"
            title={detail.data.tool.name}
            description={detail.data.tool.summary ?? undefined}
          />

          <div className="mt-4 flex flex-wrap gap-2">
            <StatusPill>{formatMinutes(detail.data.tool.estimated_duration_minutes)}</StatusPill>
            {detail.data.tool.difficulty ? (
              <StatusPill>难度 {detail.data.tool.difficulty}</StatusPill>
            ) : null}
            {detail.data.tool.risk_level ? (
              <StatusPill>风险等级 {detail.data.tool.risk_level}</StatusPill>
            ) : null}
            {detail.data.tool.current_version ? (
              <StatusPill>版本 {detail.data.tool.current_version}</StatusPill>
            ) : null}
          </div>

          {error ? (
            <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
              {error}
            </p>
          ) : null}
          {notice ? (
            <p className="mt-4 rounded-lg bg-brand-soft px-3 py-2 text-sm text-brand">{notice}</p>
          ) : null}

          <div className="mt-6 space-y-4">
            <SectionCard title="这个练习做什么" hint="适用情况与注意事项来自工具库审核内容。">
              <div className="space-y-3 text-sm text-ink">
                {detail.data.tool.goal ? <p>目标：{detail.data.tool.goal}</p> : null}
                {detail.data.tool.description ? (
                  <p className="text-muted">{detail.data.tool.description}</p>
                ) : null}
                {detail.data.tool.applicable_conditions?.length ? (
                  <div>
                    <p className="text-xs text-muted">适用于</p>
                    <ul className="mt-1 list-disc pl-5 text-sm">
                      {detail.data.tool.applicable_conditions.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {detail.data.tool.contraindications &&
                Object.keys(detail.data.tool.contraindications).length > 0 ? (
                  <div>
                    <p className="text-xs text-muted">不适用或需要留意</p>
                    <ul className="mt-1 list-disc pl-5 text-sm text-muted">
                      {Object.entries(detail.data.tool.contraindications).map(([key, value]) => (
                        <li key={key}>
                          {key}：{String(value)}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </div>
            </SectionCard>

            <SectionCard title="步骤">
              {(() => {
                const steps = detail.data.versions[0]?.content?.steps;
                if (!steps || steps.length === 0) {
                  return <p className="text-sm text-muted">该版本还没有可展示的步骤。</p>;
                }
                return (
                  <ol className="list-decimal space-y-2 pl-5 text-sm text-ink">
                    {steps.map((step, index) => (
                      <li key={`${index}-${step}`}>{step}</li>
                    ))}
                  </ol>
                );
              })()}
              {detail.data.versions[0]?.safety_notes?.length ? (
                <div className="mt-4 rounded-lg bg-canvas px-3 py-2 text-xs text-muted">
                  {detail.data.versions[0].safety_notes.join("；")}
                </div>
              ) : null}
            </SectionCard>

            <SectionCard
              title="开始练习"
              hint="可以随时暂停、跳过或放弃；状态以服务端记录为准。"
              action={
                session ? (
                  <StatusPill tone={status === "completed" ? "brand" : "muted"}>
                    {SESSION_STATUS_LABELS[session.status]}
                  </StatusPill>
                ) : undefined
              }
            >
              {!session ? (
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => void onStartNew()}
                    disabled={busy}
                    className={primaryButton}
                  >
                    {busy ? "正在创建…" : "开始练习"}
                  </button>
                  <p className="text-xs text-muted">开始会创建一次练习会话，仅你可见。</p>
                </div>
              ) : (
                <div className="space-y-4">
                  <p className="text-xs text-muted">
                    进度 {Math.round(session.completion_percent)}%
                    {session.duration_seconds ? ` · 已用 ${session.duration_seconds} 秒` : ""}
                  </p>
                  <div className="h-1.5 w-full rounded-full bg-canvas">
                    <div
                      className="h-1.5 rounded-full bg-brand"
                      style={{
                        width: `${Math.min(100, Math.max(0, session.completion_percent))}%`,
                      }}
                    />
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {status === "pending" ? (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void run(() => applySessionAction(session.id, "start"))}
                        className={primaryButton}
                      >
                        开始
                      </button>
                    ) : null}
                    {status === "in_progress" ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void run(() => applySessionAction(session.id, "pause"))}
                          className={secondaryButton}
                        >
                          暂停
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void run(() => applySessionAction(session.id, "complete", 100))
                          }
                          className={primaryButton}
                        >
                          完成练习
                        </button>
                      </>
                    ) : null}
                    {status === "paused" ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void run(() => applySessionAction(session.id, "resume"))}
                          className={primaryButton}
                        >
                          继续
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void run(() => applySessionAction(session.id, "complete", 100))
                          }
                          className={secondaryButton}
                        >
                          直接完成
                        </button>
                      </>
                    ) : null}
                    {status === "in_progress" || status === "paused" || status === "pending" ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void run(() => applySessionAction(session.id, "skip"))}
                          className={subtleButton}
                        >
                          跳过
                        </button>
                        {confirmAbandon ? (
                          <>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() =>
                                void run(() => applySessionAction(session.id, "abandon"))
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
                            放弃
                          </button>
                        )}
                      </>
                    ) : null}
                  </div>
                </div>
              )}
            </SectionCard>

            {session && (status === "completed" || status === "skipped") ? (
              <SectionCard
                title="练习反馈"
                hint={feedbackSaved?.note ?? "自评不代表临床疗效，只用于你自己回看。"}
              >
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void onFeedback();
                  }}
                  className="space-y-4"
                >
                  <div className="grid gap-4 sm:grid-cols-2">
                    <ScoreSelect label="这次练习有帮助吗（1-5）" value={usefulness} onChange={setUsefulness} />
                    <ScoreSelect label="难度感受（1-5）" value={difficulty} onChange={setDifficulty} />
                    <ScoreSelect label="练习前心情（1-5）" value={moodBefore} onChange={setMoodBefore} />
                    <ScoreSelect label="练习后心情（1-5）" value={moodAfter} onChange={setMoodAfter} />
                  </div>
                  <FormField label="想补充的吗">
                    <textarea
                      value={feedbackText}
                      onChange={(event) => setFeedbackText(event.target.value)}
                      rows={3}
                      maxLength={2000}
                      className={inputClass}
                      placeholder="哪个部分对你最有帮助，或哪里让你不舒服。"
                    />
                  </FormField>
                  <FormField label="愿意再做一次吗">
                    <div className="flex gap-2">
                      {[
                        { label: "愿意", value: true },
                        { label: "不愿意", value: false },
                      ].map((option) => (
                        <button
                          key={option.label}
                          type="button"
                          aria-pressed={wouldRepeat === option.value}
                          onClick={() => setWouldRepeat(option.value)}
                          className={
                            wouldRepeat === option.value
                              ? "rounded-lg bg-brand px-3 py-1.5 text-xs text-white"
                              : "rounded-lg border border-line px-3 py-1.5 text-xs text-muted"
                          }
                        >
                          {option.label}
                        </button>
                      ))}
                    </div>
                  </FormField>
                  <button type="submit" disabled={busy} className={primaryButton}>
                    {busy ? "提交中…" : "提交反馈"}
                  </button>
                </form>
              </SectionCard>
            ) : null}
          </div>
        </>
      ) : null}
    </div>
  );
}
