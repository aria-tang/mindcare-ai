/** 工具库管理：分类、工具、版本、发布状态与执行/反馈数据。 */

import { useState } from "react";
import { Link } from "react-router-dom";

import {
  createTool,
  createToolCategory,
  createToolVersion,
  disableTool,
  fetchToolFeedback,
  getAdminTool,
  listAdminTools,
  listToolCategories,
  listToolExecutions,
  publishTool,
  reviewToolVersion,
  setCurrentToolVersion,
  submitToolVersion,
  type AdminTool,
  type ToolDetail,
} from "../../features/admin/tools-api";
import { useAdminQuery } from "../../features/admin/use-admin-query";
import {
  EmptyState,
  ErrorState,
  FormField,
  LoadingState,
  Notice,
  PageHeader,
  SectionCard,
  StatusPill,
  dangerButton,
  inputClass,
  primaryButton,
  secondaryButton,
  subtleButton,
  tableCell,
  tableHeadCell,
} from "../../components/states";
import { formatDateTime } from "../../lib/format";
import { normalizeError } from "../../lib/errors";

const TOOL_STATUS: { value: string; label: string; tone: "muted" | "brand" | "warn" | "danger" | "success" }[] = [
  { value: "draft", label: "草稿", tone: "muted" },
  { value: "reviewing", label: "审核中", tone: "warn" },
  { value: "published", label: "已发布", tone: "success" },
  { value: "disabled", label: "已停用", tone: "danger" },
];

const REVIEW_LABELS: Record<string, string> = {
  draft: "草稿",
  pending: "待审核",
  approved: "审核通过",
  rejected: "审核拒绝",
};

const EXECUTION_TONE: Record<string, "muted" | "brand" | "warn" | "danger" | "success"> = {
  requested: "warn",
  pending_approval: "warn",
  succeeded: "success",
  failed: "danger",
  timeout: "danger",
  denied: "danger",
};

function toolStatusMeta(status: string) {
  return (
    TOOL_STATUS.find((item) => item.value === status) ?? {
      value: status,
      label: status,
      tone: "muted" as const,
    }
  );
}

export function AdminToolsPage() {
  const [status, setStatus] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [keyword, setKeyword] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [selected, setSelected] = useState<ToolDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // 新建分类
  const [categoryCode, setCategoryCode] = useState("");
  const [categoryName, setCategoryName] = useState("");
  // 新建工具
  const [showCreate, setShowCreate] = useState(false);
  const [newCode, setNewCode] = useState("");
  const [newName, setNewName] = useState("");
  const [newCategory, setNewCategory] = useState("");
  const [newGoal, setNewGoal] = useState("");
  const [newDuration, setNewDuration] = useState("");
  // 新建版本
  const [versionContent, setVersionContent] = useState("");
  const [versionSafety, setVersionSafety] = useState("");
  const [versionEvidence, setVersionEvidence] = useState("");

  const categories = useAdminQuery(listToolCategories, "tool-categories");
  const tools = useAdminQuery(
    () =>
      listAdminTools({
        status: status || undefined,
        categoryId: categoryId || undefined,
        q: keyword || undefined,
      }),
    `tools-${status}-${categoryId}-${keyword}`,
  );
  const executions = useAdminQuery(() => listToolExecutions({ limit: 20 }), "tool-executions");
  const feedback = useAdminQuery(fetchToolFeedback, "tool-feedback");

  const runAction = async (busyKey: string, task: () => Promise<string>) => {
    setBusy(busyKey);
    setActionError(null);
    setNotice(null);
    try {
      setNotice(await task());
      await tools.reload();
      if (selected) {
        setSelected(await getAdminTool(selected.tool.id));
      }
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusy(null);
    }
  };

  const openTool = async (tool: AdminTool) => {
    setBusy(`open-${tool.id}`);
    setActionError(null);
    try {
      setSelected(await getAdminTool(tool.id));
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusy(null);
    }
  };

  const onCreateCategory = async () => {
    setBusy("create-category");
    setActionError(null);
    try {
      await createToolCategory({
        code: categoryCode.trim(),
        name: categoryName.trim(),
        description: null,
      });
      setCategoryCode("");
      setCategoryName("");
      setNotice("已创建分类。");
      await categories.reload();
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusy(null);
    }
  };

  const onCreateTool = async () => {
    setBusy("create-tool");
    setActionError(null);
    try {
      const tool = await createTool({
        category_id: newCategory,
        code: newCode.trim(),
        name: newName.trim(),
        goal: newGoal.trim() || null,
        estimated_duration_minutes: newDuration ? Number(newDuration) : null,
      });
      setNewCode("");
      setNewName("");
      setNewGoal("");
      setNewDuration("");
      setShowCreate(false);
      setNotice("已创建工具草稿，请补充版本并提交审核。");
      await tools.reload();
      setSelected(await getAdminTool(tool.id));
    } catch (err) {
      setActionError(normalizeError(err).message);
    } finally {
      setBusy(null);
    }
  };

  const onCreateVersion = async () => {
    if (!selected) return;
    let content: Record<string, unknown> | null = null;
    if (versionContent.trim()) {
      try {
        content = JSON.parse(versionContent) as Record<string, unknown>;
      } catch {
        setActionError("版本内容不是合法 JSON，请检查后重试。");
        return;
      }
    }
    await runAction("create-version", async () => {
      await createToolVersion(selected.tool.id, {
        content,
        safety_notes: versionSafety.trim()
          ? versionSafety.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
          : null,
        evidence_sources: versionEvidence.trim()
          ? versionEvidence.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
          : null,
      });
      setVersionContent("");
      setVersionSafety("");
      setVersionEvidence("");
      return "已创建新版本草稿，提交审核后可进入审核工作台。";
    });
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Tool Library"
        title="工具库管理"
        description="工具状态由后端状态机推进：创建草稿 → 提交版本审核 → 审核通过 → 发布。前端不直接改写状态。"
        actions={
          <>
            <Link to="/admin/tool-reviews" className={secondaryButton}>
              审核工作台
            </Link>
            <button
              type="button"
              onClick={() => {
                void tools.reload();
                void categories.reload();
                void executions.reload();
                void feedback.reload();
              }}
              className={secondaryButton}
            >
              刷新
            </button>
          </>
        }
      />

      {notice ? <Notice tone="success">{notice}</Notice> : null}
      {actionError ? <Notice tone="error">{actionError}</Notice> : null}

      <div className="grid gap-4 lg:grid-cols-3">
        <SectionCard title="分类" hint="分类用于用户端浏览与推荐的路由。">
          {categories.loading ? <LoadingState rows={2} /> : null}
          {categories.error ? <ErrorState error={categories.error} onRetry={categories.reload} /> : null}
          {categories.data ? (
            categories.data.length === 0 ? (
              <EmptyState title="还没有分类" description="先在右侧创建分类，再创建工具。" />
            ) : (
              <ul className="space-y-2">
                {categories.data.map((item) => (
                  <li key={item.id} className="flex items-center justify-between gap-2 rounded-xl border border-line px-3 py-2">
                    <span className="min-w-0">
                      <span className="block truncate text-sm text-ink">{item.name}</span>
                      <span className="block text-xs text-muted">{item.code}</span>
                    </span>
                    <StatusPill tone={item.status === "active" ? "brand" : "muted"}>
                      {item.status}
                    </StatusPill>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>

        <SectionCard title="新建分类">
          <div className="space-y-3">
            <FormField label="编码" hint="英文，唯一">
              <input
                value={categoryCode}
                onChange={(event) => setCategoryCode(event.target.value)}
                className={inputClass}
                placeholder="breathing"
              />
            </FormField>
            <FormField label="名称">
              <input
                value={categoryName}
                onChange={(event) => setCategoryName(event.target.value)}
                className={inputClass}
                placeholder="呼吸放松"
              />
            </FormField>
            <button
              type="button"
              onClick={() => void onCreateCategory()}
              disabled={busy !== null || !categoryCode.trim() || !categoryName.trim()}
              className={primaryButton}
            >
              创建分类
            </button>
          </div>
        </SectionCard>

        <SectionCard
          title="新建工具"
          hint="新建后为草稿状态，需要至少一个审核通过的版本才能发布。"
          action={
            <button type="button" onClick={() => setShowCreate((prev) => !prev)} className={subtleButton}>
              {showCreate ? "收起" : "展开"}
            </button>
          }
        >
          {showCreate ? (
            <div className="space-y-3">
              <FormField label="分类">
                <select
                  value={newCategory}
                  onChange={(event) => setNewCategory(event.target.value)}
                  className={inputClass}
                >
                  <option value="">请选择分类</option>
                  {(categories.data ?? []).map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </FormField>
              <FormField label="编码" hint="英文，唯一">
                <input
                  value={newCode}
                  onChange={(event) => setNewCode(event.target.value)}
                  className={inputClass}
                  placeholder="box_breathing"
                />
              </FormField>
              <FormField label="名称">
                <input
                  value={newName}
                  onChange={(event) => setNewName(event.target.value)}
                  className={inputClass}
                  placeholder="4-7-8 呼吸"
                />
              </FormField>
              <FormField label="目标" hint="可选">
                <input
                  value={newGoal}
                  onChange={(event) => setNewGoal(event.target.value)}
                  className={inputClass}
                  placeholder="在紧张时快速稳定呼吸"
                />
              </FormField>
              <FormField label="预计时长（分钟）" hint="可选">
                <input
                  value={newDuration}
                  onChange={(event) => setNewDuration(event.target.value)}
                  type="number"
                  min={1}
                  max={180}
                  className={inputClass}
                />
              </FormField>
              <button
                type="button"
                onClick={() => void onCreateTool()}
                disabled={busy !== null || !newCategory || !newCode.trim() || !newName.trim()}
                className={primaryButton}
              >
                创建工具草稿
              </button>
            </div>
          ) : (
            <p className="text-xs text-muted">展开后可填写基础信息，创建后进入草稿状态。</p>
          )}
        </SectionCard>
      </div>

      <SectionCard
        title="工具列表"
        hint="状态与版本审核结果均以服务端返回为准。"
        action={
          <div className="flex flex-wrap items-center gap-2">
            <select
              value={categoryId}
              onChange={(event) => setCategoryId(event.target.value)}
              aria-label="按分类筛选"
              className={`${inputClass} w-auto`}
            >
              <option value="">全部分类</option>
              {(categories.data ?? []).map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
            <select
              value={status}
              onChange={(event) => setStatus(event.target.value)}
              aria-label="按状态筛选"
              className={`${inputClass} w-auto`}
            >
              <option value="">全部状态</option>
              {TOOL_STATUS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
            <form
              className="flex gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                setKeyword(searchInput.trim());
              }}
            >
              <input
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="搜索名称或编码"
                aria-label="搜索工具"
                className={`${inputClass} w-40`}
              />
              <button type="submit" className={subtleButton}>
                搜索
              </button>
            </form>
          </div>
        }
      >
        {tools.loading ? <LoadingState rows={3} /> : null}
        {tools.error ? <ErrorState error={tools.error} onRetry={tools.reload} /> : null}
        {tools.data && !tools.loading ? (
          tools.data.length === 0 ? (
            <EmptyState title="没有匹配的工具" description="调整筛选条件，或先创建工具草稿。" />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[820px] border-collapse">
                <thead>
                  <tr className="border-b border-line">
                    <th className={tableHeadCell}>名称</th>
                    <th className={tableHeadCell}>分类</th>
                    <th className={tableHeadCell}>状态</th>
                    <th className={tableHeadCell}>当前版本</th>
                    <th className={tableHeadCell}>风险等级</th>
                    <th className={tableHeadCell}>时长</th>
                    <th className={tableHeadCell}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {tools.data.map((tool) => {
                    const meta = toolStatusMeta(tool.status);
                    return (
                      <tr key={tool.id} className="border-b border-line/70">
                        <td className={tableCell}>
                          <span className="block font-medium">{tool.name}</span>
                          <span className="mt-0.5 block text-xs text-muted">{tool.code}</span>
                        </td>
                        <td className={`${tableCell} text-xs text-muted`}>{tool.category_code}</td>
                        <td className={tableCell}>
                          <StatusPill tone={meta.tone}>{meta.label}</StatusPill>
                        </td>
                        <td className={tableCell}>
                          <span className="text-xs text-muted">
                            {tool.current_version ?? "—"}
                            {tool.current_version_review_status
                              ? ` · ${REVIEW_LABELS[tool.current_version_review_status] ?? tool.current_version_review_status}`
                              : ""}
                          </span>
                        </td>
                        <td className={tableCell}>
                          <StatusPill tone={tool.risk_level === "high" ? "danger" : "muted"}>
                            {tool.risk_level}
                          </StatusPill>
                        </td>
                        <td className={`${tableCell} tabular-nums`}>
                          {tool.estimated_duration_minutes ? `${tool.estimated_duration_minutes} 分钟` : "—"}
                        </td>
                        <td className={tableCell}>
                          <button
                            type="button"
                            onClick={() => void openTool(tool)}
                            disabled={busy !== null}
                            className={subtleButton}
                          >
                            详情
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )
        ) : null}
      </SectionCard>

      {selected ? (
        <SectionCard
          title={`工具详情 · ${selected.tool.name}`}
          hint="发布与停用都会写入审计日志；发布要求存在审核通过的版本。"
          action={
            <button type="button" onClick={() => setSelected(null)} className={subtleButton}>
              关闭
            </button>
          }
        >
          <div className="grid gap-2 text-sm sm:grid-cols-2">
            <p className="text-muted">
              状态：<span className="text-ink">{toolStatusMeta(selected.tool.status).label}</span>
            </p>
            <p className="text-muted">
              分类：<span className="text-ink">{selected.tool.category_code}</span>
            </p>
            <p className="text-muted">
              目标：<span className="text-ink">{selected.tool.goal ?? "—"}</span>
            </p>
            <p className="text-muted">
              简介：<span className="text-ink">{selected.tool.summary ?? "—"}</span>
            </p>
          </div>

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() =>
                void runAction("publish", async () => {
                  await publishTool(selected.tool.id);
                  return "已发布该工具。";
                })
              }
              disabled={busy !== null}
              className={primaryButton}
            >
              发布
            </button>
            <button
              type="button"
              onClick={() =>
                void runAction("disable", async () => {
                  await disableTool(selected.tool.id);
                  return "已停用该工具，用户端不再展示。";
                })
              }
              disabled={busy !== null}
              className={dangerButton}
            >
              停用
            </button>
          </div>

          <div className="mt-5">
            <p className="text-xs font-medium text-ink">版本</p>
            {selected.versions.length === 0 ? (
              <p className="mt-2 text-xs text-muted">还没有版本，请在下方创建第一个版本草稿。</p>
            ) : (
              <ul className="mt-2 space-y-2">
                {selected.versions.map((version) => (
                  <li key={version.id} className="rounded-xl border border-line px-3 py-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm text-ink">
                        v{version.version}
                        <span className="ml-2 text-xs text-muted">
                          {REVIEW_LABELS[version.review_status] ?? version.review_status}
                        </span>
                      </span>
                      <span className="flex flex-wrap gap-1.5">
                        <button
                          type="button"
                          disabled={busy !== null || version.review_status !== "draft"}
                          onClick={() =>
                            void runAction(`submit-${version.id}`, async () => {
                              await submitToolVersion(selected.tool.id, version.id);
                              return "已提交审核，可在审核工作台处理。";
                            })
                          }
                          className={subtleButton}
                        >
                          提交审核
                        </button>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() =>
                            void runAction(`approve-${version.id}`, async () => {
                              await reviewToolVersion(selected.tool.id, version.id, true);
                              return "该版本已审核通过。";
                            })
                          }
                          className={subtleButton}
                        >
                          审核通过
                        </button>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() =>
                            void runAction(`reject-${version.id}`, async () => {
                              await reviewToolVersion(selected.tool.id, version.id, false, "后台复审未通过");
                              return "该版本已拒绝。";
                            })
                          }
                          className={subtleButton}
                        >
                          拒绝
                        </button>
                        <button
                          type="button"
                          disabled={busy !== null || version.review_status !== "approved"}
                          onClick={() =>
                            void runAction(`current-${version.id}`, async () => {
                              await setCurrentToolVersion(selected.tool.id, version.id);
                              return "已设为当前版本。";
                            })
                          }
                          className={subtleButton}
                        >
                          设为当前版本
                        </button>
                      </span>
                    </div>
                    {version.safety_notes && version.safety_notes.length > 0 ? (
                      <p className="mt-1.5 text-xs leading-relaxed text-muted">
                        安全提示：{version.safety_notes.join("；")}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="mt-5 rounded-xl bg-canvas px-3 py-3">
            <p className="text-xs font-medium text-ink">新建版本</p>
            <p className="mt-1 text-xs text-muted">
              版本内容为结构化定义，需符合工具库 Schema；留空则由后端使用默认模板。
            </p>
            <div className="mt-2 space-y-2">
              <textarea
                value={versionContent}
                onChange={(event) => setVersionContent(event.target.value)}
                rows={4}
                className={inputClass}
                placeholder='{"steps": [...]}'
              />
              <input
                value={versionSafety}
                onChange={(event) => setVersionSafety(event.target.value)}
                className={inputClass}
                placeholder="安全提示，逗号分隔"
              />
              <input
                value={versionEvidence}
                onChange={(event) => setVersionEvidence(event.target.value)}
                className={inputClass}
                placeholder="证据来源，逗号分隔"
              />
              <button
                type="button"
                onClick={() => void onCreateVersion()}
                disabled={busy !== null}
                className={secondaryButton}
              >
                {busy === "create-version" ? "创建中…" : "创建版本草稿"}
              </button>
            </div>
          </div>
        </SectionCard>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        <SectionCard title="执行记录" hint="仅展示执行元数据，不展示用户对话内容。">
          {executions.loading ? <LoadingState rows={2} /> : null}
          {executions.error ? <ErrorState error={executions.error} onRetry={executions.reload} /> : null}
          {executions.data && !executions.loading ? (
            executions.data.length === 0 ? (
              <EmptyState title="暂无执行记录" description="有工具被调用后会出现在这里。" />
            ) : (
              <ul className="divide-y divide-line">
                {executions.data.map((item) => (
                  <li key={item.id} className="flex items-start justify-between gap-3 py-2 first:pt-0 last:pb-0">
                    <div className="min-w-0">
                      <p className="truncate text-sm text-ink">
                        {item.tool_name} · v{item.tool_version}
                      </p>
                      <p className="mt-0.5 text-xs text-muted">
                        {item.risk_level}
                        {item.approval_required ? " · 需审批" : ""}
                        {item.latency_ms !== null ? ` · ${item.latency_ms}ms` : ""}
                        {item.error_code ? ` · ${item.error_code}` : ""}
                      </p>
                    </div>
                    <div className="shrink-0 text-right">
                      <StatusPill tone={EXECUTION_TONE[item.status] ?? "muted"}>{item.status}</StatusPill>
                      <p className="mt-1 text-xs text-muted">{formatDateTime(item.created_at)}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </SectionCard>

        <SectionCard title="用户反馈分析" hint={feedback.data?.note ?? "反馈来自推荐动作与练习完成情况。"}>
          {feedback.loading ? <LoadingState rows={2} /> : null}
          {feedback.error ? <ErrorState error={feedback.error} onRetry={feedback.reload} /> : null}
          {feedback.data ? (
            <div className="space-y-4">
              <p className="text-sm text-ink">累计反馈 {feedback.data.total_feedback} 条</p>
              <div className="grid grid-cols-2 gap-2">
                {Object.entries(feedback.data.actions).map(([action, count]) => (
                  <div key={action} className="rounded-xl bg-canvas px-3 py-2">
                    <p className="text-xs text-muted">{action}</p>
                    <p className="mt-0.5 text-lg font-semibold tabular-nums text-ink">{count}</p>
                  </div>
                ))}
              </div>
              {feedback.data.top_rejection_reasons.length > 0 ? (
                <div>
                  <p className="text-xs font-medium text-ink">主要拒绝原因</p>
                  <ul className="mt-1.5 space-y-1">
                    {feedback.data.top_rejection_reasons.map(([reason, count]) => (
                      <li key={reason} className="flex items-center justify-between text-xs text-muted">
                        <span className="truncate">{reason}</span>
                        <span className="tabular-nums">{count}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {Object.keys(feedback.data.acceptance_rate_by_tool).length > 0 ? (
                <div>
                  <p className="text-xs font-medium text-ink">各工具接受率</p>
                  <ul className="mt-1.5 space-y-1">
                    {Object.entries(feedback.data.acceptance_rate_by_tool).map(([name, rate]) => (
                      <li key={name} className="flex items-center justify-between text-xs text-muted">
                        <span className="truncate">{name}</span>
                        <span className="tabular-nums">{(rate * 100).toFixed(1)}%</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : null}
        </SectionCard>
      </div>
    </div>
  );
}
