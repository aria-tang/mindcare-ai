import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import {
  cancelExecution,
  getConversation,
  listMessages,
  sendMessage,
  type Conversation,
  type Message,
} from "../../features/conversations/api";
import {
  confirmRecord,
  listCandidates as listEmotionCandidates,
  rejectRecord,
  type EmotionRecord,
} from "../../features/emotions/api";
import {
  changeGoalStatus,
  confirmGoal,
  listCandidates as listGoalCandidates,
  type GrowthGoal,
} from "../../features/growth/api";
import { normalizeError } from "../../lib/errors";
import {
  LoadingState,
  Notice,
  StatusPill,
  dangerButton,
  inputClass,
  primaryButton,
  secondaryButton,
  subtleButton,
} from "../../components/states";

/** 单页消息条数：首次进入取最新一页，向上回溯沿用同一页大小。 */
const PAGE_SIZE = 30;

/** SSE `citation` 事件：只展示知识来源，不据此推断权限或安全结论。 */
type Citation = {
  message_id?: string;
  source_id?: string;
  title?: string;
  snippet?: string;
  rank?: number;
};

/** 对话产生的候选需要用户确认后才会写入（§14.6.1）。 */
type ActionCards = { emotions: EmotionRecord[]; goals: GrowthGoal[] };

function parseCitation(data: Record<string, unknown>): Citation {
  return {
    message_id: typeof data.message_id === "string" ? data.message_id : undefined,
    source_id: typeof data.source_id === "string" ? data.source_id : undefined,
    title: typeof data.title === "string" ? data.title : undefined,
    snippet: typeof data.snippet === "string" ? data.snippet : undefined,
    rank: typeof data.rank === "number" ? data.rank : undefined,
  };
}

/** 乐观消息只有本地 id，刷新历史时需要识别并剔除。 */
function isLocalMessage(message: Message): boolean {
  return message.public_id.startsWith("local-");
}

export function ChatSessionPage() {
  const { conversationId = "" } = useParams();
  const [conversation, setConversation] = useState<Conversation | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [streamingText, setStreamingText] = useState<string | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [hasOlder, setHasOlder] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [citations, setCitations] = useState<Citation[]>([]);
  const [cards, setCards] = useState<ActionCards>({ emotions: [], goals: [] });
  const [cardBusy, setCardBusy] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const messagesRef = useRef<Message[]>([]);
  // 向上插入历史消息时不要自动滚到底部，否则会把用户拉回最新一页
  const skipAutoScrollRef = useRef(false);

  useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [detail, history] = await Promise.all([
        getConversation(conversationId),
        listMessages(conversationId, { limit: PAGE_SIZE }),
      ]);
      setConversation(detail);
      setMessages(history);
      setHasOlder(history.length === PAGE_SIZE);
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setLoading(false);
    }
  }, [conversationId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (skipAutoScrollRef.current) {
      skipAutoScrollRef.current = false;
      return;
    }
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, streamingText]);

  /** 加载更早的一页历史，插到当前列表头部。 */
  const loadOlder = useCallback(async () => {
    const oldest = messagesRef.current.find((item) => !isLocalMessage(item));
    if (!oldest || loadingOlder) return;
    setLoadingOlder(true);
    setError(null);
    try {
      const page = await listMessages(conversationId, {
        beforeSequence: oldest.sequence,
        limit: PAGE_SIZE,
      });
      skipAutoScrollRef.current = true;
      setMessages((prev) => [...page, ...prev]);
      setHasOlder(page.length === PAGE_SIZE);
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setLoadingOlder(false);
    }
  }, [conversationId, loadingOlder]);

  /**
   * 流结束后以服务端为准补齐尾部消息；同时刷新会话详情，
   * 空会话的标题由后端在首条消息落库时自动生成。
   */
  const refreshHistory = useCallback(async () => {
    const known = messagesRef.current.filter((item) => !isLocalMessage(item));
    const cursor = known.length > 0 ? known[known.length - 1].sequence : 0;
    try {
      const tail = await listMessages(conversationId, { afterSequence: cursor, limit: 200 });
      setMessages((prev) => [...prev.filter((item) => !isLocalMessage(item)), ...tail]);
    } catch {
      /* 保留已有消息，避免流结束后清空界面 */
    }
    try {
      setConversation(await getConversation(conversationId));
    } catch {
      /* 标题刷新失败不影响消息展示 */
    }
  }, [conversationId]);

  /** 拉取本轮对话产生的候选（情绪/目标），作为可确认的业务行动卡片。 */
  const loadCards = useCallback(async () => {
    const [emotions, goals] = await Promise.allSettled([
      listEmotionCandidates(3),
      listGoalCandidates(3),
    ]);
    setCards({
      emotions: emotions.status === "fulfilled" ? emotions.value.items : [],
      goals: goals.status === "fulfilled" ? goals.value.items : [],
    });
  }, []);

  useEffect(() => {
    void loadCards();
  }, [loadCards]);

  const onConfirmEmotion = async (record: EmotionRecord, action: "confirm" | "reject") => {
    setCardBusy(record.id);
    setError(null);
    try {
      if (action === "confirm") {
        await confirmRecord(record.id, record.version);
      } else {
        await rejectRecord(record.id, undefined, record.version);
      }
      await loadCards();
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setCardBusy(null);
    }
  };

  const onConfirmGoal = async (goal: GrowthGoal, action: "confirm" | "abandon") => {
    setCardBusy(goal.id);
    setError(null);
    try {
      if (action === "confirm") {
        await confirmGoal(goal.id, goal.version);
      } else {
        await changeGoalStatus(goal.id, "abandoned", goal.version, "用户在对话中放弃该目标");
      }
      await loadCards();
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setCardBusy(null);
    }
  };

  const handleSend = async () => {
    const content = draft.trim();
    if (!content || streaming) return;
    setDraft("");
    setError(null);
    setNotice(null);
    setStreaming(true);
    setStreamingText("");
    setCitations([]);

    const optimistic: Message = {
      public_id: `local-${Date.now()}`,
      role: "user",
      content_text: content,
      status: "pending",
      sequence: messages.length + 1,
      created_at: null,
    };
    setMessages((prev) => [...prev, optimistic]);
    // 空会话的首条消息会成为标题（后端同样按前 30 字命名），先本地回显避免闪跳
    if (conversation && !conversation.title) {
      setConversation({ ...conversation, title: content.slice(0, 30) });
    }

    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await sendMessage(conversationId, content, {
        signal: controller.signal,
        onEvent: (event) => {
          if (event.event === "content_delta") {
            const delta = event.data.delta;
            if (typeof delta === "string") {
              setStreamingText((prev) => (prev ?? "") + delta);
            }
          } else if (event.event === "safety_notice") {
            const message = event.data.message;
            if (typeof message === "string") setNotice(message);
          } else if (event.event === "citation") {
            const citation = parseCitation(event.data);
            if (citation.title || citation.snippet) {
              setCitations((prev) => [...prev, citation]);
            }
          } else if (event.event === "error") {
            const message = event.data.message;
            setError(typeof message === "string" ? message : "回复生成失败，请稍后重试");
          }
        },
      });
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(normalizeError(err).message);
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setStreamingText(null);
      await refreshHistory();
      void loadCards();
    }
  };

  const handleCancel = async () => {
    abortRef.current?.abort();
    try {
      await cancelExecution(conversationId);
    } catch {
      /* 取消是尽力而为，界面以服务端历史为准 */
    }
  };

  const onComposerKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void handleSend();
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="sticky top-0 z-10 border-b border-line bg-surface/95 px-4 py-3 backdrop-blur sm:px-6">
        <div className="mx-auto flex w-full max-w-3xl items-center justify-between gap-3">
          <div className="min-w-0">
            <Link to="/chat" className="text-xs text-muted transition-colors hover:text-brand-strong">
              ← 返回对话列表
            </Link>
            <h1 className="mt-1 truncate text-base font-semibold text-ink">
              {conversation?.title?.trim() || "新的对话"}
            </h1>
          </div>
          <p className="hidden shrink-0 text-xs text-muted sm:block">对话内容不会被用于公开展示</p>
        </div>
      </header>

      <div className="flex-1 overflow-y-auto px-4 py-6 sm:px-6">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-4">
          {loading ? <LoadingState label="正在加载对话…" /> : null}
          {!loading && hasOlder ? (
            <div className="flex justify-center">
              <button
                type="button"
                onClick={() => void loadOlder()}
                disabled={loadingOlder}
                className={subtleButton}
              >
                {loadingOlder ? "正在加载…" : "加载更早的消息"}
              </button>
            </div>
          ) : null}
          {!loading && messages.length === 0 && streaming === false ? (
            <div className="rounded-2xl border border-dashed border-line bg-surface px-5 py-8 text-center">
              <p className="text-sm text-ink">说说此刻的感受吧</p>
              <p className="mt-1 text-xs text-muted">
                你可以从「最近让我有点累的是……」开始，也可以只说一句。
              </p>
            </div>
          ) : null}

          {messages.map((message) => {
            const isUser = message.role === "user";
            const sources = citations.filter((item) => item.message_id === message.public_id);
            return (
              <div key={message.public_id} className={isUser ? "flex justify-end" : "flex justify-start"}>
                <div className="max-w-[85%]">
                  <div
                    className={[
                      "rounded-2xl px-4 py-3 text-sm leading-relaxed whitespace-pre-wrap",
                      isUser
                        ? "bg-brand-strong text-white"
                        : "border border-line bg-surface text-ink",
                    ].join(" ")}
                  >
                    {message.content_text ?? ""}
                    {message.status === "failed" ? (
                      <span className="mt-1 block text-xs text-danger-strong">该条回复未成功生成</span>
                    ) : null}
                  </div>
                  {!isUser && sources.length > 0 ? <SourceList items={sources} /> : null}
                </div>
              </div>
            );
          })}

          {streaming ? (
            <div className="flex justify-start">
              <div className="max-w-[85%] rounded-2xl border border-line bg-surface px-4 py-3 text-sm leading-relaxed whitespace-pre-wrap">
                {streamingText ? (
                  streamingText
                ) : (
                  <span className="inline-flex items-center gap-1 text-muted">
                    <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-brand" />
                    正在回应…
                  </span>
                )}
              </div>
            </div>
          ) : null}

          {streaming && citations.length > 0 ? <SourceList items={citations} /> : null}

          {cards.emotions.length > 0 || cards.goals.length > 0 ? (
            <div className="rounded-2xl border border-brand/30 bg-brand-soft/60 px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-medium text-brand-strong">需要你确认</p>
                <StatusPill tone="brand">
                  {cards.emotions.length + cards.goals.length} 条候选
                </StatusPill>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-muted">
                以下是这轮对话里整理出的候选，只有你确认后才会写入情绪日记或成长目标。
              </p>
              <ul className="mt-3 space-y-2">
                {cards.emotions.map((record) => (
                  <li key={record.id} className="rounded-xl bg-surface px-3 py-2.5 text-sm">
                    <p className="text-ink">
                      情绪候选 · 心情 {record.mood_score}/5
                      {record.emotion_tags.length ? ` · ${record.emotion_tags.join(" / ")}` : ""}
                    </p>
                    <p className="mt-1 text-xs leading-relaxed text-muted">{record.summary}</p>
                    <div className="mt-2.5 flex gap-2">
                      <button
                        type="button"
                        disabled={cardBusy === record.id}
                        onClick={() => void onConfirmEmotion(record, "confirm")}
                        className={primaryButton}
                      >
                        确认保存
                      </button>
                      <button
                        type="button"
                        disabled={cardBusy === record.id}
                        onClick={() => void onConfirmEmotion(record, "reject")}
                        className={secondaryButton}
                      >
                        不保存
                      </button>
                    </div>
                  </li>
                ))}
                {cards.goals.map((goal) => (
                  <li key={goal.id} className="rounded-xl bg-surface px-3 py-2.5 text-sm">
                    <p className="text-ink">目标候选 · {goal.title}</p>
                    {goal.description ? (
                      <p className="mt-1 text-xs leading-relaxed text-muted">{goal.description}</p>
                    ) : null}
                    <div className="mt-2.5 flex gap-2">
                      <button
                        type="button"
                        disabled={cardBusy === goal.id}
                        onClick={() => void onConfirmGoal(goal, "confirm")}
                        className={primaryButton}
                      >
                        确认目标
                      </button>
                      <button
                        type="button"
                        disabled={cardBusy === goal.id}
                        onClick={() => void onConfirmGoal(goal, "abandon")}
                        className={secondaryButton}
                      >
                        不保存
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {notice ? <Notice tone="warning">{notice}</Notice> : null}
          {error ? <Notice tone="error">{error}</Notice> : null}
          <div ref={bottomRef} />
        </div>
      </div>

      <div className="border-t border-line bg-surface px-4 py-3 sm:px-6">
        <div className="mx-auto w-full max-w-3xl">
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onComposerKeyDown}
            rows={3}
            maxLength={4000}
            placeholder="输入你想说的内容，Enter 发送，Shift+Enter 换行"
            className={`${inputClass} resize-none`}
          />
          <div className="mt-2 flex items-center justify-between gap-3">
            <p className="text-xs text-muted">
              {draft.length > 0 ? `${draft.length}/4000` : "对话内容不会用于公开展示"}
            </p>
            {streaming ? (
              <button type="button" onClick={() => void handleCancel()} className={dangerButton}>
                停止生成
              </button>
            ) : (
              <button
                type="button"
                onClick={() => void handleSend()}
                disabled={!draft.trim()}
                className={primaryButton}
              >
                发送
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

/** 知识来源：仅展示检索到的公开知识条目，不展示内部检索细节。 */
function SourceList({ items }: { items: Citation[] }) {
  return (
    <details className="mt-2 rounded-xl border border-line bg-canvas px-3 py-2 text-xs">
      <summary className="cursor-pointer text-muted">知识来源（{items.length}）</summary>
      <ul className="mt-2 space-y-2">
        {items.map((item, index) => (
          <li key={item.source_id ?? `${item.title ?? "source"}-${index}`}>
            <p className="text-ink">{item.title ?? "知识条目"}</p>
            {item.snippet ? <p className="mt-0.5 leading-relaxed text-muted">{item.snippet}</p> : null}
          </li>
        ))}
      </ul>
    </details>
  );
}
