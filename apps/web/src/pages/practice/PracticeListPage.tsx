import { useState } from "react";
import { Link } from "react-router-dom";

import {
  EmptyState,
  ErrorState,
  LoadingState,
  PageHeader,
  PermissionNotice,
  SectionCard,
  StatusPill,
  inputClass,
  isPermissionError,
  pageContainer,
  secondaryButton,
} from "../../components/states";
import {
  SESSION_STATUS_LABELS,
  listCategories,
  listSessions,
  listTools,
} from "../../features/practice/api";
import { formatDateTime, formatMinutes } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

export function PracticeListPage() {
  const categories = useResource(() => listCategories(), []);
  const [category, setCategory] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [keyword, setKeyword] = useState("");

  const tools = useResource(
    () => listTools({ category: category ?? undefined, q: keyword || undefined }),
    [category, keyword],
  );
  const sessions = useResource(() => listSessions({ limit: 5 }), []);

  return (
    <div className={pageContainer}>
      <PageHeader
        title="自助练习中心"
        description="练习来自结构化工具库，只提供已经发布的版本。你可以随时跳过或放弃，不需要勉强自己。"
      />

      <div className="mt-6 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setCategory(null)}
          className={
            category === null
              ? "rounded-full bg-brand-soft px-3 py-1.5 text-xs font-medium text-brand-strong ring-1 ring-brand/40"
              : "rounded-full border border-line px-3 py-1.5 text-xs text-muted transition-colors hover:border-brand/50 hover:text-ink"
          }
        >
          全部
        </button>
        {(categories.data ?? []).map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setCategory(item.id)}
            className={
              category === item.id
                ? "rounded-full bg-brand-soft px-3 py-1.5 text-xs font-medium text-brand-strong ring-1 ring-brand/40"
                : "rounded-full border border-line px-3 py-1.5 text-xs text-muted transition-colors hover:border-brand/50 hover:text-ink"
            }
          >
            {item.name}
          </button>
        ))}
      </div>

      <form
        className="mt-4 flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          setKeyword(search.trim());
        }}
      >
        <input
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="搜索练习，例如「呼吸」「压力」"
          aria-label="搜索练习"
          className={inputClass}
        />
        <button type="submit" className={secondaryButton}>
          搜索
        </button>
      </form>

      <div className="mt-6">
        {tools.loading ? <LoadingState label="正在加载练习…" rows={3} /> : null}
        {tools.error ? (
          isPermissionError(tools.error) ? (
            <PermissionNotice />
          ) : (
            <ErrorState error={tools.error} onRetry={() => void tools.reload()} />
          )
        ) : null}
        {tools.data && !tools.loading ? (
          tools.data.length === 0 ? (
            <EmptyState
              title="这个筛选条件下还没有练习"
              description="工具库由后台审核发布，内容补齐后会自动出现在这里。"
            />
          ) : (
            <ul className="grid gap-3 sm:grid-cols-2">
              {tools.data.map((tool) => (
                <li key={tool.id}>
                  <Link
                    to={`/practice/${tool.id}`}
                    className="flex h-full flex-col rounded-2xl border border-line bg-surface p-5 transition-colors hover:border-brand hover:bg-brand-soft/30"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <h2 className="text-base font-semibold text-ink">{tool.name}</h2>
                      <StatusPill>{formatMinutes(tool.estimated_duration_minutes)}</StatusPill>
                    </div>
                    <p className="mt-2 flex-1 text-sm leading-relaxed text-muted">
                      {tool.summary ?? tool.goal ?? "暂无简介"}
                    </p>
                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {(tool.tags ?? []).slice(0, 3).map((tag) => (
                        <StatusPill key={tag}>{tag}</StatusPill>
                      ))}
                      {tool.difficulty ? <StatusPill>{tool.difficulty}</StatusPill> : null}
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
          )
        ) : null}
      </div>

      <div className="mt-4">
        <SectionCard title="最近的练习" hint="只显示你自己的练习记录。">
          {sessions.loading ? <LoadingState rows={2} /> : null}
          {sessions.error ? (
            <ErrorState error={sessions.error} onRetry={() => void sessions.reload()} />
          ) : null}
          {sessions.data && !sessions.loading ? (
            sessions.data.items.length === 0 ? (
              <EmptyState title="还没有练习记录" description="从上面的工具里挑一个开始吧。" />
            ) : (
              <ul className="divide-y divide-line">
                {sessions.data.items.map((item) => (
                  <li
                    key={item.id}
                    className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0 text-sm"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-ink">{item.tool_name ?? "自助练习"}</p>
                      <p className="mt-0.5 text-xs text-muted">
                        {formatDateTime(item.started_at ?? item.created_at)}
                      </p>
                    </div>
                    <StatusPill tone={item.status === "completed" ? "brand" : "muted"}>
                      {SESSION_STATUS_LABELS[item.status]}
                    </StatusPill>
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
