import { useEffect, useMemo, useRef, useState } from "react";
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
  getSession,
  getTool,
  recordStep,
  submitFeedback,
  type PracticeFeedback,
  type PracticeSessionDetail,
  type PracticeStepEvent,
  type SessionAction,
  type ToolVersion,
} from "../../features/practice/api";
import { normalizeError } from "../../lib/errors";
import { formatMinutes } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

const SCORE_OPTIONS = [1, 2, 3, 4, 5];
const NO_EVENTS: PracticeStepEvent[] = [];

/** 播放器使用的步骤视图：身份为 `s{index+1}`，与后端归一化规则一致。 */
type PlayerStep = {
  stepId: string;
  text: string;
  durationSeconds: number | null;
  tip: string | null;
};

function buildSteps(content: ToolVersion["content"]): PlayerStep[] {
  const rawSteps = content?.steps ?? [];
  const details = content?.step_details ?? [];
  return rawSteps.map((raw, index) => {
    const detail = details[index] ?? null;
    const duration = detail?.duration_seconds;
    const tip = detail?.tip;
    return {
      stepId: `s${index + 1}`,
      text: typeof raw === "string" ? raw : "",
      durationSeconds: typeof duration === "number" && duration > 0 ? duration : null,
      tip: typeof tip === "string" && tip.trim() ? tip.trim() : null,
    };
  });
}

function stepIdOfEvent(event: PracticeStepEvent, steps: PlayerStep[]): string | null {
  const payload = event.payload ?? {};
  const stepId = payload.step_id;
  if (typeof stepId === "string" && steps.some((step) => step.stepId === stepId)) {
    return stepId;
  }
  const index = payload.step_index;
  if (typeof index === "number" && steps[index]) return steps[index].stepId;
  return null;
}

function collectStepIds(
  events: PracticeStepEvent[],
  steps: PlayerStep[],
  eventType: string,
): Set<string> {
  const ids = new Set<string>();
  for (const event of events) {
    if (event.event_type !== eventType) continue;
    const stepId = stepIdOfEvent(event, steps);
    if (stepId) ids.add(stepId);
  }
  return ids;
}

function formatStepDuration(seconds: number): string {
  if (seconds < 60) return `建议 ${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return rest ? `建议 ${minutes} 分 ${rest} 秒` : `建议 ${minutes} 分钟`;
}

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

  const [sessionDetail, setSessionDetail] = useState<PracticeSessionDetail | null>(null);
  const [currentIndex, setCurrentIndex] = useState(0);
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

  const session = sessionDetail?.session ?? null;
  const status = session?.status;

  /** 同一会话内同一步只上报一次 STEP_STARTED。 */
  const startedStepsRef = useRef<Set<string>>(new Set());
  const seededSessionRef = useRef<string | null>(null);
  const refreshSeqRef = useRef(0);

  const activeVersion = useMemo(() => {
    if (!detail.data) return null;
    const versions = detail.data.versions;
    const matched = session?.tool_version
      ? versions.find((item) => item.version === session.tool_version)
      : undefined;
    return matched ?? versions[0] ?? null;
  }, [detail.data, session?.tool_version]);

  const steps = useMemo(() => buildSteps(activeVersion?.content ?? null), [activeVersion]);
  const events = sessionDetail?.events ?? NO_EVENTS;
  const completedStepIds = useMemo(
    () => collectStepIds(events, steps, "STEP_COMPLETED"),
    [events, steps],
  );

  const safeIndex = steps.length === 0 ? 0 : Math.min(currentIndex, steps.length - 1);
  const currentStep = steps[safeIndex] ?? null;
  const isLastStep = steps.length > 0 && safeIndex === steps.length - 1;
  const currentStepDone = currentStep ? completedStepIds.has(currentStep.stepId) : false;
  const remainingSteps = steps.length - completedStepIds.size;

  // 首次拿到会话（新建或恢复）时，用服务端事件定位到第一个未完成的步骤。
  useEffect(() => {
    if (!session || steps.length === 0) return;
    if (seededSessionRef.current === session.id) return;
    seededSessionRef.current = session.id;
    startedStepsRef.current = collectStepIds(events, steps, "STEP_STARTED");
    if (session.status === "in_progress") {
      const done = collectStepIds(events, steps, "STEP_COMPLETED");
      const firstPending = steps.findIndex((step) => !done.has(step.stepId));
      setCurrentIndex(firstPending === -1 ? steps.length - 1 : firstPending);
    } else {
      setCurrentIndex(0);
    }
  }, [session, steps, events]);

  // 进入某一步时上报 STEP_STARTED（组件内 Set 去重，不影响进度）。
  useEffect(() => {
    if (!session || status !== "in_progress" || !currentStep) return;
    if (startedStepsRef.current.has(currentStep.stepId)) return;
    startedStepsRef.current.add(currentStep.stepId);
    recordStep(session.id, {
      event_type: "STEP_STARTED",
      step_id: currentStep.stepId,
      step_index: safeIndex,
      event_key: crypto.randomUUID(),
      payload: null,
    }).then(
      () => {
        // 每次上报后重新拉取会话详情，进度条只读服务端 completion_percent。
        void refreshSession(session.id).catch(() => undefined);
      },
      (err) => {
        startedStepsRef.current.delete(currentStep.stepId);
        setError(normalizeError(err).message);
      },
    );
  }, [session, status, currentStep, safeIndex]);

  const refreshSession = async (sessionId: string): Promise<PracticeSessionDetail> => {
    // 只采用最新一次请求的结果，避免并发上报时旧响应覆盖新进度。
    const seq = ++refreshSeqRef.current;
    const next = await getSession(sessionId);
    if (seq === refreshSeqRef.current) setSessionDetail(next);
    return next;
  };

  const runAction = async (action: SessionAction) => {
    if (!session) return;
    setBusy(true);
    setError(null);
    try {
      await applySessionAction(session.id, action);
      await refreshSession(session.id);
      setConfirmAbandon(false);
      if (action === "pause") setNotice("已暂停，进度已保存在服务端。");
      if (action === "resume") setNotice("已继续本次练习，可以从上次未完成的步骤接着做。");
      if (action === "skip") setNotice("已跳过这次练习，可以回看步骤但进度不再变化。");
      if (action === "abandon") setNotice("已退出并放弃这次练习。");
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
    setConfirmAbandon(false);
    try {
      // 用户点击开始即确认创建会话（后端要求 confirmed=true），随后进入进行中。
      const created = await createSession({
        tool_id: detail.data.tool.id,
        tool_version_id: version?.id ?? null,
      });
      await applySessionAction(created.id, "start");
      setCurrentIndex(0);
      await refreshSession(created.id);
      setNotice("练习已开始，跟着当前步骤做，完成后点「已完成，下一步」。");
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusy(false);
    }
  };

  const onStepDone = async () => {
    if (!session || !currentStep) return;
    if (currentStepDone) {
      if (!isLastStep) setCurrentIndex(safeIndex + 1);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await recordStep(session.id, {
        event_type: "STEP_COMPLETED",
        step_id: currentStep.stepId,
        step_index: safeIndex,
        event_key: crypto.randomUUID(),
        payload: null,
      });
      const next = await refreshSession(session.id);
      if (next.session.status === "in_progress" && !isLastStep) setCurrentIndex(safeIndex + 1);
      if (isLastStep) setNotice("所有步骤已完成，可以结束本次练习。");
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setBusy(false);
    }
  };

  const onFinish = async () => {
    if (!session) return;
    setBusy(true);
    setError(null);
    try {
      await applySessionAction(session.id, "complete");
      const next = await refreshSession(session.id);
      if (next.session.status === "completed") {
        setNotice("练习已完成，可以在下方记录这次的自评。");
      }
    } catch (err) {
      // 后端在还有未完成步骤时返回 422，展示原文并回到第一个未完成的步骤补齐。
      setError(normalizeError(err).message);
      try {
        const next = await refreshSession(session.id);
        const done = collectStepIds(next.events, steps, "STEP_COMPLETED");
        const firstPending = steps.findIndex((step) => !done.has(step.stepId));
        if (firstPending >= 0) setCurrentIndex(firstPending);
      } catch {
        // 刷新失败时保留当前展示，错误信息已在上方呈现。
      }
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

  const statusHint = (() => {
    switch (status) {
      case "pending":
        return "会话尚未开始，点下方「开始练习」进入分步播放。";
      case "paused":
        return "会话已暂停，进度保存在服务端；点「继续」回到未完成的步骤。";
      case "completed":
        return "练习已完成，步骤仅供回看。";
      case "skipped":
        return "练习已跳过，步骤仅供回看。";
      case "abandoned":
        return "练习已放弃，步骤仅供回看。";
      default:
        return null;
    }
  })();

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

            <SectionCard
              title="分步练习"
              hint={
                status === "in_progress"
                  ? "跟着当前步骤做，完成后点「已完成，下一步」；进度只按服务端记录的已完成步骤计算。"
                  : session
                    ? "当前会话不在进行中，步骤只供查看。"
                    : "点下方「开始练习」进入分步播放。"
              }
              action={
                steps.length > 0 ? (
                  <StatusPill tone={status === "in_progress" ? "brand" : "muted"}>
                    第 {safeIndex + 1} / {steps.length} 步
                  </StatusPill>
                ) : undefined
              }
            >
              {steps.length === 0 || !currentStep ? (
                <p className="text-sm text-muted">该版本还没有可展示的步骤。</p>
              ) : (
                <div className="space-y-3">
                  <div className="rounded-xl border border-line bg-canvas px-4 py-4">
                    <p className="text-xs text-muted">
                      第 {safeIndex + 1} 步 · 共 {steps.length} 步
                    </p>
                    <p className="mt-2 break-words text-sm leading-relaxed text-ink">
                      {currentStep.text}
                    </p>
                    {currentStep.durationSeconds || currentStep.tip ? (
                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        {currentStep.durationSeconds ? (
                          <StatusPill>{formatStepDuration(currentStep.durationSeconds)}</StatusPill>
                        ) : null}
                        {currentStep.tip ? (
                          <p className="min-w-0 break-words text-xs text-muted">{currentStep.tip}</p>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  {status === "in_progress" ? (
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        disabled={busy || safeIndex === 0}
                        onClick={() => setCurrentIndex(Math.max(0, safeIndex - 1))}
                        className={secondaryButton}
                      >
                        上一步
                      </button>
                      {isLastStep && currentStepDone ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void onFinish()}
                          className={primaryButton}
                        >
                          {busy ? "处理中…" : "完成练习"}
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void onStepDone()}
                          className={primaryButton}
                        >
                          {busy
                            ? "记录中…"
                            : currentStepDone
                              ? "下一步"
                              : isLastStep
                                ? "标记本步完成"
                                : "已完成，下一步"}
                        </button>
                      )}
                    </div>
                  ) : null}

                  {status === "in_progress" && isLastStep && remainingSteps > 0 ? (
                    <p className="text-xs text-muted">
                      还有 {remainingSteps} 个步骤未完成，补齐后才能结束练习。
                    </p>
                  ) : null}

                  {statusHint ? (
                    <p className="rounded-lg bg-canvas px-3 py-2 text-xs text-muted">{statusHint}</p>
                  ) : null}
                </div>
              )}
              {activeVersion?.safety_notes?.length ? (
                <div className="mt-4 rounded-lg bg-canvas px-3 py-2 text-xs text-muted">
                  {activeVersion.safety_notes.join("；")}
                </div>
              ) : null}
            </SectionCard>

            <SectionCard
              title="练习状态"
              hint="可以随时暂停、跳过或退出；进度以服务端记录为准，不提供手动改进度。"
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
                        onClick={() => void runAction("start")}
                        className={primaryButton}
                      >
                        开始
                      </button>
                    ) : null}
                    {status === "in_progress" ? (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void runAction("pause")}
                        className={secondaryButton}
                      >
                        暂停
                      </button>
                    ) : null}
                    {status === "paused" ? (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void runAction("resume")}
                        className={primaryButton}
                      >
                        继续
                      </button>
                    ) : null}
                    {status === "in_progress" || status === "paused" || status === "pending" ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void runAction("skip")}
                          className={subtleButton}
                        >
                          跳过
                        </button>
                        {confirmAbandon ? (
                          <>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void runAction("abandon")}
                              className={dangerButton}
                            >
                              确认退出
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
                            退出练习
                          </button>
                        )}
                      </>
                    ) : null}
                  </div>
                  {confirmAbandon ? (
                    <p className="text-xs text-muted">
                      退出会放弃这次练习，已完成的步骤仍会保留在记录里，但不会再计入进度。
                    </p>
                  ) : null}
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
