import { useState } from "react";

import {
  EmptyState,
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
  CONSENT_LABELS,
  MEMORY_CATEGORY_LABELS,
  MEMORY_SENSITIVITY_LABELS,
  confirmMemory,
  deleteMemory,
  getExtractionStatus,
  getMemorySettings,
  listConsents,
  listMemories,
  listPendingMemories,
  recordConsent,
  rejectMemory,
  updateMemory,
  updateMemorySettings,
  type ConsentType,
  type MemoryCategory,
  type MemoryItem,
} from "../../features/memory/api";
import { normalizeError } from "../../lib/errors";
import { formatDateTime } from "../../lib/format";
import { useResource } from "../../lib/use-resource";

const CATEGORIES = Object.keys(MEMORY_CATEGORY_LABELS) as MemoryCategory[];

/** 授权按用途分组：数据处理授权与记忆授权互相独立，不能互相替代。 */
const CONSENT_GROUPS: { title: string; items: ConsentType[] }[] = [
  {
    title: "数据处理授权",
    items: ["sensitive_data_processing"],
  },
  {
    title: "记忆授权",
    items: ["long_term_memory", "sensitive_memory"],
  },
];

const CONSENT_HINTS: Record<string, string> = {
  sensitive_data_processing:
    "允许保存情绪记录等敏感数据。情绪日记保存前必须授予此项，与记忆授权相互独立。",
  long_term_memory: "允许把明确范围内的信息作为跨会话长期记忆保存；不代表自动提取已开启。",
  sensitive_memory: "仅允许处理已列明的敏感类别记忆；不等于情绪日记等敏感数据处理授权。",
};

export function MemoryPage() {
  const pending = useResource(() => listPendingMemories(), []);
  const saved = useResource(() => listMemories({ limit: 100 }), []);
  const settings = useResource(() => getMemorySettings(), []);
  const consents = useResource(() => listConsents(), []);
  const extraction = useResource(() => getExtractionStatus(), []);

  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editing, setEditing] = useState<MemoryItem | null>(null);
  const [editContent, setEditContent] = useState("");
  const [editCategory, setEditCategory] = useState<MemoryCategory>("preference");
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);

  const refreshMemories = async () => {
    await Promise.all([pending.reload(), saved.reload()]);
  };

  const run = async (task: () => Promise<unknown>, message?: string) => {
    setError(null);
    try {
      await task();
      if (message) setNotice(message);
    } catch (err) {
      setError(normalizeError(err).message);
    }
  };

  const onCandidate = async (memory: MemoryItem, action: "confirm" | "reject") => {
    setBusyId(memory.id);
    await run(async () => {
      if (action === "confirm") {
        await confirmMemory(memory.id, memory.version);
      } else {
        await rejectMemory(memory.id, memory.version);
      }
      await refreshMemories();
    }, action === "confirm" ? "已保存这条记忆。" : "已忽略这条候选。");
    setBusyId(null);
  };

  const onSaveEdit = async () => {
    if (!editing) return;
    setBusyId(editing.id);
    await run(async () => {
      await updateMemory(editing.id, {
        expected_version: editing.version,
        content: editContent.trim(),
        category: editCategory,
      });
      setEditing(null);
      await refreshMemories();
    }, "已更新记忆内容。");
    setBusyId(null);
  };

  const onDelete = async (memory: MemoryItem) => {
    setBusyId(memory.id);
    await run(async () => {
      await deleteMemory(memory.id);
      setConfirmingDelete(null);
      await refreshMemories();
    }, "已删除这条记忆，检索不再使用它。");
    setBusyId(null);
  };

  const onToggleSetting = async (key: "extraction_enabled" | "retrieval_enabled") => {
    if (!settings.data) return;
    await run(async () => {
      const next = await updateMemorySettings({ [key]: !settings.data?.[key] });
      settings.setData(next);
      await extraction.reload();
    });
  };

  const consentStatus = (type: ConsentType): string =>
    consents.data?.find((item) => item.consent_type === type)?.status ?? "not_granted";

  const onConsent = async (type: ConsentType, action: "grant" | "withdraw") => {
    await run(async () => {
      await recordConsent(type, action);
      await Promise.all([consents.reload(), settings.reload(), extraction.reload()]);
    }, action === "grant" ? `已授权：${CONSENT_LABELS[type]}` : `已撤回：${CONSENT_LABELS[type]}`);
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-6 py-8">
      <PageHeader
        title="我的记忆"
        description="记忆只用于让对话更连贯。你可以逐条确认、修改或删除，也可以随时关闭提取与检索。"
      />

      {notice ? (
        <p className="mt-4 rounded-lg bg-brand-soft px-3 py-2 text-sm text-brand">{notice}</p>
      ) : null}
      {error ? (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </p>
      ) : null}

      <div className="mt-6 space-y-4">
        <SectionCard title="待确认的候选记忆" hint="敏感内容只有你确认后才会生效。">
          {extraction.data ? (
            <p className="mb-3 rounded-lg bg-canvas px-3 py-2 text-xs text-muted">
              {extraction.data.reason}
              {extraction.data.note ? ` ${extraction.data.note}` : ""}
            </p>
          ) : null}
          {pending.loading ? <LoadingState /> : null}
          {pending.error ? (
            isPermissionError(pending.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={pending.error} onRetry={() => void pending.reload()} />
            )
          ) : null}
          {pending.data && !pending.loading ? (
            pending.data.length === 0 ? (
              <EmptyState
                title="没有待确认的候选"
                description={
                  extraction.data?.reason ?? "对话中产生的记忆候选会出现在这里。"
                }
              />
            ) : (
              <ul className="space-y-3">
                {pending.data.map((memory) => (
                  <li key={memory.id} className="rounded-xl border border-line px-3 py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusPill>{MEMORY_CATEGORY_LABELS[memory.category]}</StatusPill>
                      <StatusPill tone={memory.sensitivity === "normal" ? "muted" : "warn"}>
                        {MEMORY_SENSITIVITY_LABELS[memory.sensitivity]}
                      </StatusPill>
                      <span className="text-xs text-muted">{formatDateTime(memory.created_at)}</span>
                    </div>
                    <p className="mt-2 text-sm text-ink">{memory.content}</p>
                    <div className="mt-3 flex gap-2">
                      <button
                        type="button"
                        disabled={busyId === memory.id}
                        onClick={() => void onCandidate(memory, "confirm")}
                        className={primaryButton}
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        disabled={busyId === memory.id}
                        onClick={() => void onCandidate(memory, "reject")}
                        className={secondaryButton}
                      >
                        不保存
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>

        <SectionCard title="已保存的记忆" hint="删除后不会再被检索使用。">
          {saved.loading ? <LoadingState /> : null}
          {saved.error ? (
            isPermissionError(saved.error) ? (
              <PermissionNotice />
            ) : (
              <ErrorState error={saved.error} onRetry={() => void saved.reload()} />
            )
          ) : null}
          {saved.data && !saved.loading ? (
            saved.data.length === 0 ? (
              <EmptyState title="还没有保存的记忆" description="确认候选记忆后，会出现在这里。" />
            ) : (
              <ul className="divide-y divide-line">
                {saved.data.map((memory) => (
                  <li key={memory.id} className="py-3">
                    {editing?.id === memory.id ? (
                      <div className="space-y-3">
                        <FormField label="记忆内容">
                          <textarea
                            value={editContent}
                            onChange={(event) => setEditContent(event.target.value)}
                            rows={3}
                            maxLength={500}
                            className={inputClass}
                          />
                        </FormField>
                        <FormField label="分类">
                          <select
                            value={editCategory}
                            onChange={(event) =>
                              setEditCategory(event.target.value as MemoryCategory)
                            }
                            className={inputClass}
                          >
                            {CATEGORIES.map((item) => (
                              <option key={item} value={item}>
                                {MEMORY_CATEGORY_LABELS[item]}
                              </option>
                            ))}
                          </select>
                        </FormField>
                        <div className="flex gap-2">
                          <button
                            type="button"
                            disabled={busyId === memory.id || !editContent.trim()}
                            onClick={() => void onSaveEdit()}
                            className={primaryButton}
                          >
                            保存修改
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditing(null)}
                            className={secondaryButton}
                          >
                            取消
                          </button>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="flex flex-wrap items-center gap-2">
                          <StatusPill>{MEMORY_CATEGORY_LABELS[memory.category]}</StatusPill>
                          <StatusPill tone={memory.sensitivity === "normal" ? "muted" : "warn"}>
                            {MEMORY_SENSITIVITY_LABELS[memory.sensitivity]}
                          </StatusPill>
                          <span className="text-xs text-muted">
                            更新于 {formatDateTime(memory.updated_at ?? memory.created_at)}
                          </span>
                        </div>
                        <p className="mt-2 text-sm text-ink">{memory.content}</p>
                        <div className="mt-2 flex flex-wrap gap-1">
                          <button
                            type="button"
                            onClick={() => {
                              setEditing(memory);
                              setEditContent(memory.content);
                              setEditCategory(memory.category);
                            }}
                            className={subtleButton}
                          >
                            编辑
                          </button>
                          {confirmingDelete === memory.id ? (
                            <>
                              <button
                                type="button"
                                disabled={busyId === memory.id}
                                onClick={() => void onDelete(memory)}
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
                              onClick={() => setConfirmingDelete(memory.id)}
                              className={subtleButton}
                            >
                              删除
                            </button>
                          )}
                        </div>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>

        <SectionCard title="记忆设置" hint="关闭后不再提取新记忆，也不在对话中检索已有记忆。">
          {settings.loading ? <LoadingState /> : null}
          {settings.error ? (
            isPermissionError(settings.error) ? (
              <PermissionNotice message="长期记忆尚未授权，请先在下方完成授权。" />
            ) : (
              <ErrorState error={settings.error} onRetry={() => void settings.reload()} />
            )
          ) : null}
          {settings.data ? (
            <ul className="space-y-3 text-sm">
              <li className="flex items-center justify-between gap-3">
                <div>
                  <p className="text-ink">自动提取新记忆</p>
                  <p className="text-xs text-muted">从对话中提取候选，仍需你逐条确认。</p>
                </div>
                <button
                  type="button"
                  aria-pressed={settings.data.extraction_enabled}
                  onClick={() => void onToggleSetting("extraction_enabled")}
                  className={
                    settings.data.extraction_enabled
                      ? "rounded-full bg-brand px-3 py-1 text-xs text-white"
                      : "rounded-full border border-line px-3 py-1 text-xs text-muted"
                  }
                >
                  {settings.data.extraction_enabled ? "已开启" : "已关闭"}
                </button>
              </li>
              <li className="flex items-center justify-between gap-3">
                <div>
                  <p className="text-ink">在对话中检索记忆</p>
                  <p className="text-xs text-muted">关闭后回复不再引用已保存记忆。</p>
                </div>
                <button
                  type="button"
                  aria-pressed={settings.data.retrieval_enabled}
                  onClick={() => void onToggleSetting("retrieval_enabled")}
                  className={
                    settings.data.retrieval_enabled
                      ? "rounded-full bg-brand px-3 py-1 text-xs text-white"
                      : "rounded-full border border-line px-3 py-1 text-xs text-muted"
                  }
                >
                  {settings.data.retrieval_enabled ? "已开启" : "已关闭"}
                </button>
              </li>
              <li className="rounded-lg bg-canvas px-3 py-2 text-xs text-muted">
                三者关系：授权决定「允许保存什么」，自动提取决定「是否从对话生成候选」，
                检索决定「回复是否引用已有记忆」。关闭自动提取不会删除已保存记忆；撤回授权会同时停止提取与检索。
              </li>
              <li className="text-xs text-muted">
                记忆策略版本：{settings.data.policy_version}
              </li>
            </ul>
          ) : null}
        </SectionCard>

        <SectionCard title="授权管理" hint="授权与撤回都会留痕，撤回后立即生效。">
          {consents.loading ? <LoadingState /> : null}
          {consents.error ? (
            <ErrorState error={consents.error} onRetry={() => void consents.reload()} />
          ) : null}
          {consents.data ? (
            <div className="space-y-5">
              {CONSENT_GROUPS.map((group) => (
                <div key={group.title}>
                  <p className="text-xs font-medium uppercase tracking-wide text-muted">
                    {group.title}
                  </p>
                  <ul className="mt-2 space-y-3">
                    {group.items.map((type) => {
                      const status = consentStatus(type);
                      const granted = status === "granted";
                      const updatedAt =
                        consents.data?.find((item) => item.consent_type === type)?.updated_at ??
                        null;
                      return (
                        <li
                          key={type}
                          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line px-3 py-3"
                        >
                          <div className="min-w-0">
                            <p className="text-sm text-ink">{CONSENT_LABELS[type]}</p>
                            <p className="mt-1 text-xs text-muted">{CONSENT_HINTS[type] ?? ""}</p>
                            <p className="mt-1 text-xs text-muted">
                              {granted ? "已授权" : "未授权"} · {formatDateTime(updatedAt)}
                            </p>
                          </div>
                          <button
                            type="button"
                            onClick={() => void onConsent(type, granted ? "withdraw" : "grant")}
                            className={granted ? secondaryButton : primaryButton}
                          >
                            {granted ? "撤回授权" : "授权"}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))}
            </div>
          ) : null}
        </SectionCard>
      </div>
    </div>
  );
}
