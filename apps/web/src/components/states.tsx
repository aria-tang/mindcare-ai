/** 页面级通用 UI：统一按钮、输入框、卡片、状态与加载/空/错误提示。 */

import type { ReactNode } from "react";

import type { NormalizedError } from "../lib/errors";

// ------------------------------------------------------------------ 布局容器

/** 用户端内容区宽度上限：默认 5xl，长表单页用 medium，阅读型页面用 narrow。 */
export const pageContainer = "mx-auto w-full max-w-5xl px-4 py-8 sm:px-6 lg:px-8";
export const mediumContainer = "mx-auto w-full max-w-4xl px-4 py-8 sm:px-6 lg:px-8";
export const narrowContainer = "mx-auto w-full max-w-3xl px-4 py-8 sm:px-6 lg:px-8";

// ------------------------------------------------------------------ 控件

export const primaryButton =
  "inline-flex items-center justify-center gap-2 rounded-xl bg-brand-strong px-4 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:bg-brand-strong/90 disabled:cursor-not-allowed disabled:opacity-50";
export const secondaryButton =
  "inline-flex items-center justify-center gap-2 rounded-xl border border-line bg-surface px-4 py-2 text-sm text-ink transition-colors hover:border-brand hover:bg-brand-soft/60 disabled:cursor-not-allowed disabled:opacity-50";
export const subtleButton =
  "inline-flex items-center justify-center gap-1 rounded-lg px-2.5 py-1.5 text-xs text-muted transition-colors hover:bg-brand-soft hover:text-brand-strong disabled:cursor-not-allowed disabled:opacity-50";
export const dangerButton =
  "inline-flex items-center justify-center gap-1 rounded-lg border border-danger/40 bg-danger-soft px-2.5 py-1.5 text-xs font-medium text-danger-strong transition-colors hover:bg-danger/20 disabled:cursor-not-allowed disabled:opacity-50";
export const inputClass =
  "w-full rounded-xl border border-line bg-surface px-3 py-2 text-sm text-ink transition-colors placeholder:text-muted/70 hover:border-brand/50 focus:border-brand focus:outline-none disabled:cursor-not-allowed disabled:bg-canvas";

/** 管理端表格统一样式，避免各页面字号与行高不一致。 */
export const tableHeadCell =
  "px-3 py-2.5 text-left text-xs font-medium whitespace-nowrap text-muted";
export const tableCell = "px-3 py-3 align-middle text-sm text-ink";

/** 权限类错误统一按「未授权/被拒绝」呈现，不暴露内部实现细节。 */
export function isPermissionError(error: NormalizedError | null): boolean {
  if (!error) return false;
  return (
    error.status === 403 ||
    error.code === "consent_required" ||
    error.code === "forbidden" ||
    error.code === "care_consent_required"
  );
}

// ------------------------------------------------------------------ 结构与标题

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0">
        {eyebrow ? (
          <p className="text-[11px] font-medium tracking-[0.24em] text-brand-strong uppercase">
            {eyebrow}
          </p>
        ) : null}
        <h1 className="mt-1.5 text-2xl font-semibold tracking-tight text-ink">{title}</h1>
        {description ? (
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-muted">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function SectionCard({
  title,
  hint,
  action,
  children,
  tone = "default",
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
  children: ReactNode;
  tone?: "default" | "brand";
}) {
  return (
    <section
      className={`rounded-2xl border p-5 ${
        tone === "brand"
          ? "border-brand/30 bg-brand-soft/50"
          : "border-line bg-surface shadow-[0_1px_2px_rgba(38,58,52,0.04)]"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-ink">{title}</h2>
          {hint ? <p className="mt-1 text-xs leading-relaxed text-muted">{hint}</p> : null}
        </div>
        {action}
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

export function StatCard({
  label,
  value,
  hint,
  tone = "default",
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: "default" | "brand" | "warning" | "danger";
}) {
  const tones: Record<string, string> = {
    default: "border-line bg-surface",
    brand: "border-brand/30 bg-brand-soft/60",
    warning: "border-warning/40 bg-warning-soft",
    danger: "border-danger/40 bg-danger-soft",
  };
  return (
    <div className={`rounded-2xl border p-4 ${tones[tone]}`}>
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-1.5 text-2xl font-semibold tracking-tight text-ink">{value}</p>
      {hint ? <p className="mt-1 text-xs leading-relaxed text-muted">{hint}</p> : null}
    </div>
  );
}

// ------------------------------------------------------------------ 状态提示

export function Notice({
  tone = "info",
  children,
  action,
}: {
  tone?: "info" | "success" | "warning" | "error";
  children: ReactNode;
  action?: ReactNode;
}) {
  const tones: Record<string, string> = {
    info: "border-brand/30 bg-brand-soft text-brand-strong",
    success: "border-success/40 bg-success-soft text-success",
    warning: "border-warning/40 bg-warning-soft text-warning-strong",
    error: "border-danger/40 bg-danger-soft text-danger-strong",
  };
  const role = tone === "error" || tone === "warning" ? "alert" : "status";
  return (
    <div
      role={role}
      className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-4 py-3 text-sm ${tones[tone]}`}
    >
      <span className="min-w-0">{children}</span>
      {action}
    </div>
  );
}

export function LoadingState({
  label = "正在加载…",
  rows = 3,
}: {
  label?: string;
  rows?: number;
}) {
  return (
    <div role="status" aria-live="polite" className="space-y-2">
      <p className="text-sm text-muted">{label}</p>
      <div className="space-y-2" aria-hidden="true">
        {Array.from({ length: rows }).map((_, index) => (
          <div
            key={index}
            className="h-3 animate-pulse rounded-full bg-line"
            style={{ width: `${88 - index * 14}%` }}
          />
        ))}
      </div>
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div className="rounded-xl border border-dashed border-line bg-canvas px-6 py-10 text-center">
      <p className="text-sm font-medium text-ink">{title}</p>
      {description ? (
        <p className="mx-auto mt-1.5 max-w-md text-xs leading-relaxed text-muted">{description}</p>
      ) : null}
      {action ? <div className="mt-4 flex justify-center">{action}</div> : null}
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
}: {
  error: NormalizedError;
  onRetry?: () => void;
}) {
  return (
    <div role="alert" className="rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-sm text-danger-strong">
      <p>{error.message}</p>
      {onRetry ? (
        <button type="button" onClick={onRetry} className="mt-2 text-xs underline">
          重新加载
        </button>
      ) : null}
    </div>
  );
}

export function PermissionNotice({ message }: { message?: string }) {
  return (
    <Notice tone="warning">
      {message ?? "该功能需要你先在「我的记忆」中完成相应授权，授权后即可继续。"}
    </Notice>
  );
}

export function StatusPill({
  children,
  tone = "muted",
}: {
  children: ReactNode;
  tone?: "brand" | "muted" | "warn" | "danger" | "success";
}) {
  const tones: Record<string, string> = {
    brand: "bg-brand-soft text-brand-strong",
    muted: "bg-canvas text-muted",
    warn: "bg-warning-soft text-warning-strong",
    danger: "bg-danger-soft text-danger-strong",
    success: "bg-success-soft text-success",
  };
  return (
    <span
      className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs whitespace-nowrap ${tones[tone]}`}
    >
      {children}
    </span>
  );
}

// ------------------------------------------------------------------ 表单与进度

export function FormField({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="block text-sm">
      <span className="text-ink">{label}</span>
      {hint ? <span className="ml-2 text-xs text-muted">{hint}</span> : null}
      <div className="mt-1.5">{children}</div>
    </label>
  );
}

/** 轻量进度条：数值必须来自服务端返回的业务字段，不在前端推算。 */
export function ProgressBar({
  value,
  label,
}: {
  value: number;
  label?: string;
}) {
  const safe = Math.min(100, Math.max(0, value));
  return (
    <div>
      {label ? (
        <div className="mb-1.5 flex items-center justify-between text-xs text-muted">
          <span>{label}</span>
          <span className="tabular-nums">{Math.round(safe)}%</span>
        </div>
      ) : null}
      <div
        role="progressbar"
        aria-valuenow={Math.round(safe)}
        aria-valuemin={0}
        aria-valuemax={100}
        className="h-1.5 w-full overflow-hidden rounded-full bg-line"
      >
        <div className="h-full rounded-full bg-brand transition-[width]" style={{ width: `${safe}%` }} />
      </div>
    </div>
  );
}

/** 开关：只表达本地已保存的服务端状态，点击后由调用方提交接口。 */
export function Toggle({
  checked,
  onChange,
  disabled,
}: {
  checked: boolean;
  onChange: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={onChange}
      className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
        checked
          ? "border-brand/40 bg-brand-soft text-brand-strong"
          : "border-line bg-surface text-muted hover:text-ink"
      }`}
    >
      <span
        aria-hidden="true"
        className={`h-1.5 w-1.5 rounded-full ${checked ? "bg-brand-strong" : "bg-line"}`}
      />
      {checked ? "已开启" : "已关闭"}
    </button>
  );
}
