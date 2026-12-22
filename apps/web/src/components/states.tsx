/** 页面级通用 UI：统一加载、空状态、错误与权限拒绝提示。 */

import type { ReactNode } from "react";

import type { NormalizedError } from "../lib/errors";

export const primaryButton =
  "rounded-lg bg-brand px-4 py-2 text-sm text-white transition-opacity disabled:opacity-50";
export const secondaryButton =
  "rounded-lg border border-line bg-surface px-4 py-2 text-sm text-ink transition-colors hover:border-brand/40 disabled:opacity-50";
export const subtleButton =
  "rounded-lg px-3 py-1.5 text-xs text-muted transition-colors hover:bg-canvas hover:text-ink disabled:opacity-50";
export const dangerButton =
  "rounded-lg border border-red-200 px-3 py-1.5 text-xs text-red-700 transition-colors hover:bg-red-50 disabled:opacity-50";
export const inputClass =
  "w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-ink placeholder:text-muted/70";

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
      <div>
        {eyebrow ? (
          <p className="text-xs tracking-[0.3em] text-brand uppercase">{eyebrow}</p>
        ) : null}
        <h1 className="mt-2 text-xl font-semibold">{title}</h1>
        {description ? <p className="mt-1 max-w-2xl text-sm text-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap gap-2">{actions}</div> : null}
    </header>
  );
}

export function SectionCard({
  title,
  hint,
  action,
  children,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="rounded-2xl border border-line bg-surface p-5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-medium text-ink">{title}</h2>
          {hint ? <p className="mt-1 text-xs text-muted">{hint}</p> : null}
        </div>
        {action}
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

export function LoadingState({ label = "正在加载…" }: { label?: string }) {
  return (
    <p role="status" className="text-sm text-muted">
      {label}
    </p>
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
    <div className="rounded-xl border border-dashed border-line bg-canvas px-4 py-8 text-center">
      <p className="text-sm text-ink">{title}</p>
      {description ? <p className="mt-1 text-xs text-muted">{description}</p> : null}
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
    <div role="alert" className="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">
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
    <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
      {message ?? "该功能需要你先在「我的记忆」中完成相应授权，授权后即可继续。"}
    </div>
  );
}

export function StatusPill({
  children,
  tone = "muted",
}: {
  children: ReactNode;
  tone?: "brand" | "muted" | "warn" | "danger";
}) {
  const tones: Record<string, string> = {
    brand: "bg-brand-soft text-brand",
    muted: "bg-canvas text-muted",
    warn: "bg-amber-50 text-amber-800",
    danger: "bg-red-50 text-red-700",
  };
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs ${tones[tone]}`}>{children}</span>
  );
}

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
      <div className="mt-1">{children}</div>
    </label>
  );
}
