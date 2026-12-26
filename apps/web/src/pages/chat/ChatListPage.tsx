import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import {
  EmptyState,
  LoadingState,
  Notice,
  PageHeader,
  SectionCard,
  StatusPill,
  dangerButton,
  narrowContainer,
  primaryButton,
  subtleButton,
} from "../../components/states";
import {
  createConversation,
  deleteConversation,
  listConversations,
  type Conversation,
} from "../../features/conversations/api";
import { normalizeError } from "../../lib/errors";

export function ChatListPage() {
  const navigate = useNavigate();
  const [items, setItems] = useState<Conversation[]>([]);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setItems(await listConversations());
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const onCreate = async () => {
    setCreating(true);
    setError(null);
    try {
      const conversation = await createConversation();
      navigate(`/chat/${conversation.public_id}`);
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setCreating(false);
    }
  };

  const onDelete = async (item: Conversation) => {
    setDeletingId(item.public_id);
    setError(null);
    try {
      await deleteConversation(item.public_id);
      setItems((current) => current.filter((row) => row.public_id !== item.public_id));
      setConfirmingId(null);
      setNotice("已删除该对话，消息不再显示。");
    } catch (err) {
      // 删除失败时保留原记录，避免 UI 假成功
      setError(normalizeError(err).message);
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <div className={`${narrowContainer} flex flex-1 flex-col`}>
      <PageHeader
        title="对话"
        description="所有对话仅你可见，你也可以随时删除。"
        actions={
          <button type="button" onClick={onCreate} disabled={creating} className={primaryButton}>
            {creating ? "创建中…" : "开始新对话"}
          </button>
        }
      />

      {notice ? (
        <div className="mt-4">
          <Notice tone="success">{notice}</Notice>
        </div>
      ) : null}
      {error ? (
        <div className="mt-4">
          <Notice tone="error">{error}</Notice>
        </div>
      ) : null}

      <div className="mt-6 flex-1">
        {loading ? (
          <LoadingState label="正在加载对话…" rows={4} />
        ) : items.length === 0 ? (
          <EmptyState
            title="还没有对话"
            description="开始一次对话，从此刻的感受说起。"
            action={
              <button type="button" onClick={onCreate} disabled={creating} className={primaryButton}>
                开始新对话
              </button>
            }
          />
        ) : (
          <ul className="space-y-2">
            {items.map((item) => (
              <li
                key={item.public_id}
                className="rounded-2xl border border-line bg-surface px-4 py-3 transition-colors hover:border-brand/50"
              >
                <div className="flex items-center justify-between gap-4">
                  <Link
                    to={`/chat/${item.public_id}`}
                    className="flex min-w-0 flex-1 items-center justify-between gap-4"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-ink">
                        {item.title?.trim() || "未命名对话"}
                      </p>
                      <p className="mt-1 text-xs text-muted">
                        {item.last_message_at ?? item.created_at ?? ""}
                      </p>
                    </div>
                    <StatusPill>{item.status}</StatusPill>
                  </Link>
                  {confirmingId === item.public_id ? (
                    <div className="flex shrink-0 items-center gap-2">
                      <button
                        type="button"
                        disabled={deletingId === item.public_id}
                        onClick={() => void onDelete(item)}
                        className={dangerButton}
                      >
                        {deletingId === item.public_id ? "删除中…" : "确认删除"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmingId(null)}
                        className={subtleButton}
                      >
                        取消
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirmingId(item.public_id)}
                      className={subtleButton}
                    >
                      删除
                    </button>
                  )}
                </div>
                {confirmingId === item.public_id ? (
                  <p className="mt-2 text-xs leading-relaxed text-muted">
                    删除后该对话不再显示，且不可恢复；已保存的长期记忆不会被同时删除。
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="mt-6">
        <SectionCard title="对话可以怎么用" hint="这里不需要说得「对」，也不需要一次讲清楚。">
          <ul className="space-y-1.5 text-sm text-muted">
            <li>· 从此刻最占据你注意力的事情说起。</li>
            <li>· 对话里整理出的情绪或目标只是候选，需要你确认才会保存。</li>
            <li>· 任何时候都可以停止生成或直接离开。</li>
          </ul>
        </SectionCard>
      </div>
    </div>
  );
}
