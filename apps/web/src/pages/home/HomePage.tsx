import { Link } from "react-router-dom";

import {
  EmptyState,
  ErrorState,
  LoadingState,
  Notice,
  ProgressBar,
  SectionCard,
  StatCard,
  StatusPill,
  pageContainer,
  primaryButton,
  secondaryButton,
  subtleButton,
} from "../../components/states";
import { useAuth } from "../../features/auth/AuthContext";
import { getOverview as getCareOverview, type CareOverview } from "../../features/care/api";
import { listRecords as listEmotionRecords, getTrends, type EmotionRecord, type EmotionTrend } from "../../features/emotions/api";
import { listGoals } from "../../features/growth/api";
import type { GrowthGoal } from "../../features/growth/api";
import { listSessions } from "../../features/practice/api";
import type { PracticeSession } from "../../features/practice/api";
import { listRecommendations, type Recommendation } from "../../features/recommendations/api";
import { formatDate, formatDateTime } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

type Dashboard = {
  emotions: EmotionRecord[];
  trend: EmotionTrend | null;
  goals: GrowthGoal[];
  recommendations: Recommendation[];
  sessions: PracticeSession[];
  care: CareOverview | null;
  failures: string[];
};

/** 单个区块失败不拖垮整页：用 allSettled 聚合，并明确列出未加载成功的区块。 */
async function loadDashboard(): Promise<Dashboard> {
  const [emotions, trend, goals, recommendations, sessions, care] = await Promise.allSettled([
    listEmotionRecords({ limit: 5 }),
    getTrends(7),
    listGoals({ status: "active", limit: 3 }),
    listRecommendations({ surface: "home", limit: 3 }),
    listSessions({ limit: 5 }),
    getCareOverview(),
  ]);

  const failures: string[] = [];
  const pick = <T,>(result: PromiseSettledResult<T>, label: string, fallback: T): T => {
    if (result.status === "fulfilled") return result.value;
    failures.push(label);
    return fallback;
  };

  return {
    emotions: pick(emotions, "近期情绪", { items: [], total: 0, note: "" }).items,
    trend: trend.status === "fulfilled" ? trend.value : null,
    goals: pick(goals, "成长目标", { items: [], total: 0, note: "" }).items,
    recommendations: pick(recommendations, "推荐练习", []),
    sessions: pick(sessions, "最近活动", { items: [], total: 0 }).items,
    care: care.status === "fulfilled" ? care.value : null,
    failures,
  };
}

function ActivityList({
  emotions,
  sessions,
}: {
  emotions: EmotionRecord[];
  sessions: PracticeSession[];
}) {
  const items = [
    ...emotions.map((item) => ({
      key: `emotion-${item.id}`,
      at: item.occurred_at,
      label: `记录情绪：${item.summary}`,
      meta: item.emotion_tags.length ? item.emotion_tags.join(" · ") : "未标注标签",
    })),
    ...sessions.map((item) => ({
      key: `session-${item.id}`,
      at: item.created_at ?? item.started_at,
      label: `练习：${item.tool_name ?? "自助练习"}`,
      meta: `进度 ${Math.round(item.completion_percent)}%`,
    })),
  ]
    .sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""))
    .slice(0, 5);

  if (items.length === 0) {
    return <EmptyState title="还没有活动记录" description="一次对话、一条情绪记录或一次练习都会出现在这里。" />;
  }

  return (
    <ul className="divide-y divide-line">
      {items.map((item) => (
        <li key={item.key} className="flex items-start justify-between gap-3 py-2.5 first:pt-0 last:pb-0">
          <div className="min-w-0">
            <p className="truncate text-sm text-ink">{item.label}</p>
            <p className="mt-0.5 text-xs text-muted">{item.meta}</p>
          </div>
          <span className="shrink-0 text-xs text-muted">{formatDateTime(item.at)}</span>
        </li>
      ))}
    </ul>
  );
}

export function HomePage() {
  const { me } = useAuth();
  const { data, loading, error, reload } = useResource(loadDashboard, []);
  const trend = data?.trend ?? null;

  return (
    <div className={pageContainer}>
      <section className="rounded-3xl border border-line bg-gradient-to-br from-brand-soft via-surface to-surface p-6 sm:p-8">
        <p className="text-[11px] font-medium tracking-[0.24em] text-brand-strong uppercase">今日</p>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
          {me?.nickname ? `你好，${me.nickname}` : "你好"}
        </h1>
        <p className="mt-2 max-w-xl text-sm leading-relaxed text-muted">
          这里不做诊断、不开处方，也不替代专业帮助。你可以按自己的节奏使用。
        </p>
        <div className="mt-5 flex flex-wrap gap-2">
          <Link to="/chat" className={primaryButton}>
            开始一次对话
          </Link>
          <Link to="/emotions" className={secondaryButton}>
            记录情绪
          </Link>
          <Link to="/practice" className={secondaryButton}>
            做一个小练习
          </Link>
        </div>
      </section>

      {loading ? (
        <div className="mt-6">
          <LoadingState label="正在加载今日概览…" rows={4} />
        </div>
      ) : null}
      {error ? (
        <div className="mt-6">
          <ErrorState error={error} onRetry={() => void reload()} />
        </div>
      ) : null}
      {data && data.failures.length > 0 ? (
        <div className="mt-4">
          <Notice
            tone="warning"
            action={
              <button type="button" onClick={() => void reload()} className="text-xs underline">
                重试
              </button>
            }
          >
            以下区块暂时无法加载：{data.failures.join("、")}。
          </Notice>
        </div>
      ) : null}

      {data ? (
        <>
          <div className="mt-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="近 7 天情绪记录"
              value={`${trend?.sample_size ?? 0}`}
              hint={trend && trend.sample_size > 0 ? "只统计已确认的记录" : "还没有记录，随时可以补一条"}
            />
            <StatCard
              label="平均心情（7 天）"
              value={trend?.average_mood != null ? `${trend.average_mood.toFixed(1)} / 5` : "—"}
              hint="自评统计，不代表疗效结论"
            />
            <StatCard
              label="进行中的目标"
              value={`${data.goals.length}`}
              hint={data.goals[0] ? `当前：${data.goals[0].title}` : "可以从一次对话开始"}
            />
            <StatCard
              label="未读关怀提醒"
              value={`${data.care?.unread_notifications ?? 0}`}
              hint={data.care?.preferences.enabled ? "提醒已开启" : "提醒当前关闭"}
            />
          </div>

          <div className="mt-6 grid gap-4 md:grid-cols-2">
            <SectionCard
              title="情绪概览"
              hint={
                trend && trend.sample_size > 0
                  ? `近 7 天 ${trend.sample_size} 条记录，平均心情 ${
                      trend.average_mood?.toFixed(1) ?? "—"
                    } / 5`
                  : "近 7 天暂无记录"
              }
              action={
                <Link to="/emotions" className={subtleButton}>
                  查看日记
                </Link>
              }
            >
              {data.emotions.length === 0 ? (
                <EmptyState
                  title="还没有情绪记录"
                  description="可以先在对话里说说近况，或在情绪日记中手动补录。"
                  action={
                    <Link to="/emotions" className={secondaryButton}>
                      去记录
                    </Link>
                  }
                />
              ) : (
                <ul className="space-y-3">
                  {data.emotions.slice(0, 3).map((item) => (
                    <li key={item.id} className="rounded-xl bg-canvas px-3 py-2.5 text-sm">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-ink">心情 {item.mood_score}/5</span>
                        <span className="text-xs text-muted">{formatDate(item.occurred_at)}</span>
                      </div>
                      <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-muted">
                        {item.summary}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </SectionCard>

            <SectionCard
              title="成长目标"
              hint="进度按行动项完成比例计算，不代表疗效结论。"
              action={
                <Link to="/growth" className={subtleButton}>
                  管理目标
                </Link>
              }
            >
              {data.goals.length === 0 ? (
                <EmptyState
                  title="还没有进行中的目标"
                  description="可以从一次对话开始，确认一个你想尝试的小目标。"
                  action={
                    <Link to="/growth" className={secondaryButton}>
                      创建目标
                    </Link>
                  }
                />
              ) : (
                <ul className="space-y-4">
                  {data.goals.map((goal) => (
                    <li key={goal.id}>
                      <div className="flex items-center justify-between gap-2 text-sm">
                        <Link to={`/growth/${goal.id}`} className="truncate font-medium text-ink hover:text-brand-strong">
                          {goal.title}
                        </Link>
                        <span className="shrink-0 text-xs tabular-nums text-muted">
                          {Math.round(goal.progress_percent)}%
                        </span>
                      </div>
                      <div className="mt-2">
                        <ProgressBar value={goal.progress_percent} />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </SectionCard>

            <SectionCard
              title="推荐练习"
              hint="建议只来自已发布并审核通过的工具库。"
              action={
                <Link to="/practice" className={subtleButton}>
                  全部工具
                </Link>
              }
            >
              {data.recommendations.length === 0 ? (
                <EmptyState
                  title="暂时没有推荐"
                  description="可以先浏览练习中心，按分类挑选一个短练习。"
                  action={
                    <Link to="/practice" className={secondaryButton}>
                      去练习中心
                    </Link>
                  }
                />
              ) : (
                <ul className="space-y-2">
                  {data.recommendations.map((item) => (
                    <li key={item.id}>
                      <Link
                        to={`/practice/${item.tool_id}`}
                        className="block rounded-xl border border-line px-3 py-2.5 transition-colors hover:border-brand hover:bg-brand-soft/40"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm font-medium text-ink">{item.tool_name}</span>
                          <StatusPill tone="brand">随时可做</StatusPill>
                        </div>
                        <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-muted">
                          {item.reason_text ?? "根据你最近的状态推荐"}
                        </p>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </SectionCard>

            <SectionCard
              title="主动关怀"
              hint="主动关怀默认关闭，开启后按你设定的时间与频率提醒。"
              action={
                <Link to="/care" className={subtleButton}>
                  关怀设置
                </Link>
              }
            >
              {data.care ? (
                <dl className="grid gap-2 text-sm sm:grid-cols-2">
                  <div className="flex items-center justify-between gap-3 rounded-xl bg-canvas px-3 py-2">
                    <dt className="text-muted">授权状态</dt>
                    <dd>
                      {data.care.consent.status === "granted" ? (
                        <StatusPill tone="brand">已授权</StatusPill>
                      ) : (
                        <StatusPill tone="warn">未授权</StatusPill>
                      )}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3 rounded-xl bg-canvas px-3 py-2">
                    <dt className="text-muted">提醒开关</dt>
                    <dd className="text-ink">{data.care.preferences.enabled ? "已开启" : "已关闭"}</dd>
                  </div>
                  <div className="flex items-center justify-between gap-3 rounded-xl bg-canvas px-3 py-2">
                    <dt className="text-muted">下次提醒</dt>
                    <dd className="text-ink">{formatDateTime(data.care.next_scheduled_at)}</dd>
                  </div>
                  <div className="flex items-center justify-between gap-3 rounded-xl bg-canvas px-3 py-2">
                    <dt className="text-muted">未读通知</dt>
                    <dd className="text-ink">{data.care.unread_notifications}</dd>
                  </div>
                </dl>
              ) : (
                <EmptyState title="关怀设置暂不可用" description="请稍后重试或前往关怀设置页查看。" />
              )}
            </SectionCard>

            <SectionCard title="最近活动" hint="最近的记录、练习与对话痕迹。">
              <ActivityList emotions={data.emotions} sessions={data.sessions} />
            </SectionCard>
          </div>
        </>
      ) : null}

      <p className="mt-8 rounded-2xl bg-brand-soft px-4 py-3 text-xs leading-relaxed text-brand-strong">
        如果出现危机或伤害自己的想法，请优先联系当地紧急服务或可信任的专业人员。
      </p>
    </div>
  );
}
