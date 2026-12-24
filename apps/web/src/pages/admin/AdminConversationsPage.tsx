/** 会话巡检：仅元数据与安全摘要；会话正文按治理要求固定不可读。 */

import { useState } from "react";

import { getConversation, listConversations } from "../../features/admin/api";
import type { AdminConversationDetail } from "../../features/admin/api";
import { formatJson, formatTime } from "../../features/admin/format";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PageHeader,
  PermissionNotice,
  SectionCard,
  StatusPill,
  secondaryButton,
  subtleButton,
} from "../../components/states";

const PAGE_SIZE = 20;

export function AdminConversationsPage() {
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<AdminConversationDetail | null>(null);
  const [detailBusy, setDetailBusy] = useState<string | null>(null);

  const { data, error, loading, reload } = useAdminQuery(
    () => listConversations({ limit: PAGE_SIZE, offset }),
    String(offset),
  );

  async function toggleDetail(conversationId: string) {
    if (detail?.conversation.id === conversationId) {
      setDetail(null);
      return;
    }
    setDetailBusy(conversationId);
    try {
      setDetail(await getConversation(conversationId));
    } finally {
      setDetailBusy(null);
    }
  }

  const total = data?.total ?? 0;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Conversations"
        title="会话巡检"
        description="用于安全与合规巡检，只展示会话元数据和安全摘要。"
      />

      <PermissionNotice message="按隐私治理要求，会话正文对后台固定不可读（接口返回 403），此处不提供任何绕过入口。" />

      {loading && !data ? <LoadingState /> : null}
      {error ? <ErrorState error={error} onRetry={reload} /> : null}

      {data ? (
        <SectionCard
          title={`会话列表（共 ${total}）`}
          action={
            <div className="flex gap-2">
              <button
                type="button"
                className={secondaryButton}
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              >
                上一页
              </button>
              <button
                type="button"
                className={secondaryButton}
                disabled={offset + PAGE_SIZE >= total}
                onClick={() => setOffset(offset + PAGE_SIZE)}
              >
                下一页
              </button>
            </div>
          }
        >
          {data.items.length === 0 ? (
            <EmptyState title="暂无会话" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="text-xs text-muted">
                  <tr className="border-b border-line">
                    <th className="py-2 pr-3 font-normal">会话</th>
                    <th className="py-2 pr-3 font-normal">用户</th>
                    <th className="py-2 pr-3 font-normal">状态</th>
                    <th className="py-2 pr-3 font-normal">消息数</th>
                    <th className="py-2 pr-3 font-normal">最后消息</th>
                    <th className="py-2 pr-3 font-normal">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item) => (
                    <tr key={item.id} className="border-b border-line last:border-b-0">
                      <td className="py-3 pr-3 font-mono text-xs text-muted">{item.id}</td>
                      <td className="py-3 pr-3 font-mono text-xs text-muted">{item.user_id}</td>
                      <td className="py-3 pr-3">
                        <StatusPill tone={item.status === "active" ? "brand" : "muted"}>
                          {item.status}
                        </StatusPill>
                      </td>
                      <td className="py-3 pr-3 text-xs">{item.message_count}</td>
                      <td className="py-3 pr-3 text-xs text-muted">
                        {formatTime(item.last_message_at)}
                      </td>
                      <td className="py-3 pr-3">
                        <button
                          type="button"
                          className={subtleButton}
                          disabled={detailBusy === item.id}
                          onClick={() => {
                            void toggleDetail(item.id);
                          }}
                        >
                          {detail?.conversation.id === item.id ? "收起" : "安全摘要"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </SectionCard>
      ) : null}

      {detail ? (
        <SectionCard
          title={`安全摘要 · ${detail.conversation.id}`}
          hint="仅聚合风险等级与计数"
          action={
            <button type="button" className={subtleButton} onClick={() => setDetail(null)}>
              关闭
            </button>
          }
        >
          <pre className="overflow-x-auto rounded-xl bg-canvas p-3 text-xs text-ink">
            {formatJson(detail.safety_summary)}
          </pre>
        </SectionCard>
      ) : null}
    </div>
  );
}
