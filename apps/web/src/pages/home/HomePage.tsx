import { Link } from "react-router-dom";

import {
  EmptyState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusPill,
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
    <ul className="space-y-3">
      {items.map((item) => (
        <li key={item.key} className="flex items-start justify-between gap-3 text-sm">
          <div className="min-w-0">
            <p className="truncate text-ink">{item.label}</p>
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

  return (
    <div className="mx-auto w-full max-w-5xl px-6 py-10">
      <PageHeader
        eyebrow="今日"
        title={me?.nickname ? `你好，${me.nickname}` : "你好"}
        description="这里不做诊断、不开处方，也不替代专业帮助。你可以按自己的节奏使用。"
        actions={
          <>
            <Link to="/chat" className={secondaryButton}>
              开始一次对话
            </Link>
            <Link to="/emotions" className={secondaryButton}>
              记录情绪
            </Link>
          </>
        }
      />

      {loading ? <div className="mt-8"><LoadingState label="正在加载今日概览…" /></div> : null}
      {error ? (
        <div role="alert" className="mt-8 rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
          <p>{error.message}</p>
          <button type="button" onClick={() => void reload()} className="mt-2 text-xs underline">
            重新加载
          </button>
        </div>
      ) : null}
      {data && data.failures.length > 0 ? (
        <div className="mt-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900">
          以下区块暂时无法加载：{data.failures.join("、")}。
          <button type="button" onClick={() => void reload()} className="ml-1 underline">
            重试
          </button>
        </div>
      ) : null}

      {data ? (
        <div className="mt-8 grid gap-4 md:grid-cols-2">
          <SectionCard
            title="近期情绪"
            hint={
              data.trend && data.trend.sample_size > 0
                ? `近 7 天 ${data.trend.sample_size} 条记录，平均心情 ${
                    data.trend.average_mood?.toFixed(1) ?? "—"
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
                  <li key={item.id} className="text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-ink">心情 {item.mood_score}/5</span>
                      <span className="text-xs text-muted">{formatDate(item.occurred_at)}</span>
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-xs text-muted">{item.summary}</p>
                  </li>
                ))}
              </ul>
            )}
          </SectionCard>

          <SectionCard
            title="进行中的目标"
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
                      <Link to={`/growth/${goal.id}`} className="truncate font-medium text-ink hover:text-brand">
                        {goal.title}
                      </Link>
                      <span className="shrink-0 text-xs text-muted">
                        {Math.round(goal.progress_percent)}%
                      </span>
                    </div>
                    <div className="mt-2 h-1.5 w-full rounded-full bg-canvas">
                      <div
                        className="h-1.5 rounded-full bg-brand"
                        style={{ width: `${Math.min(100, Math.max(0, goal.progress_percent))}%` }}
                      />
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
              <ul className="space-y-3">
                {data.recommendations.map((item) => (
                  <li key={item.id}>
                    <Link
                      to={`/practice/${item.tool_id}`}
                      className="block rounded-xl border border-line px-3 py-2 transition-colors hover:border-brand/40"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-sm font-medium text-ink">{item.tool_name}</span>
                        <StatusPill tone="brand">随时可做</StatusPill>
                      </div>
                      <p className="mt-1 line-clamp-2 text-xs text-muted">
                        {item.reason_text ?? "根据你最近的状态推荐"}
                      </p>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </SectionCard>

          <SectionCard title="最近活动" hint="最近的记录、练习与对话痕迹。">
            <ActivityList emotions={data.emotions} sessions={data.sessions} />
          </SectionCard>

          <SectionCard
            title="关怀状态"
            hint="主动关怀默认关闭，开启后按你设定的时间与频率提醒。"
            action={
              <Link to="/care" className={subtleButton}>
                关怀设置
              </Link>
            }
          >
            {data.care ? (
              <dl className="space-y-2 text-sm">
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted">授权状态</dt>
                  <dd>
                    {data.care.consent.status === "granted" ? (
                      <StatusPill tone="brand">已授权</StatusPill>
                    ) : (
                      <StatusPill tone="warn">未授权</StatusPill>
                    )}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted">提醒开关</dt>
                  <dd className="text-ink">{data.care.preferences.enabled ? "已开启" : "已关闭"}</dd>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted">下次提醒</dt>
                  <dd className="text-ink">{formatDateTime(data.care.next_scheduled_at)}</dd>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <dt className="text-muted">未读通知</dt>
                  <dd className="text-ink">{data.care.unread_notifications}</dd>
                </div>
              </dl>
            ) : (
              <EmptyState title="关怀设置暂不可用" description="请稍后重试或前往关怀设置页查看。" />
            )}
          </SectionCard>
        </div>
      ) : null}

      <p className="mt-10 rounded-xl bg-brand-soft/60 px-4 py-3 text-xs text-brand">
        如果出现危机或伤害自己的想法，请优先联系当地紧急服务或可信任的专业人员。
      </p>
    </div>
  );
}
