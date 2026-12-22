import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import {
  createConversation,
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

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col px-6 py-8">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold">对话</h1>
          <p className="mt-1 text-sm text-muted">所有对话仅你可见，你也可以随时删除。</p>
        </div>
        <button
          type="button"
          onClick={onCreate}
          disabled={creating}
          className="rounded-lg bg-brand px-4 py-2 text-sm text-white disabled:opacity-60"
        >
          {creating ? "创建中…" : "开始新对话"}
        </button>
      </div>

      {error ? (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </p>
      ) : null}

      <div className="mt-6 flex-1">
        {loading ? (
          <p className="text-sm text-muted">正在加载…</p>
        ) : items.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-line bg-surface px-6 py-12 text-center">
            <p className="text-sm text-muted">还没有对话。开始一次对话，从此刻的感受说起。</p>
          </div>
        ) : (
          <ul className="space-y-2">
            {items.map((item) => (
              <li key={item.public_id}>
                <Link
                  to={`/chat/${item.public_id}`}
                  className="flex items-center justify-between gap-4 rounded-xl border border-line bg-surface px-4 py-3 transition-colors hover:border-brand/40"
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-ink">
                      {item.title?.trim() || "未命名对话"}
                    </p>
                    <p className="mt-1 text-xs text-muted">
                      {item.last_message_at ?? item.created_at ?? ""}
                    </p>
                  </div>
                  <span className="rounded-full bg-canvas px-2 py-0.5 text-xs text-muted">
                    {item.status}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
