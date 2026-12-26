import { Navigate, Outlet } from "react-router-dom";

import { useAuth } from "../features/auth/AuthContext";

/** 匿名页布局：登录/注册共用的居中卡片。 */
export function AuthLayout() {
  const { status } = useAuth();
  if (status === "authed") return <Navigate to="/home" replace />;

  return (
    <div className="relative flex min-h-full items-center justify-center overflow-hidden px-4 py-10">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-40 left-1/2 h-72 w-[36rem] -translate-x-1/2 rounded-full bg-brand-soft blur-3xl"
      />
      <div className="relative w-full max-w-md">
        <header className="mb-8 text-center">
          <span
            aria-hidden="true"
            className="mx-auto flex h-11 w-11 items-center justify-center rounded-2xl bg-brand-soft text-base font-semibold text-brand-strong"
          >
            M
          </span>
          <p className="mt-3 text-[11px] font-medium tracking-[0.24em] text-brand-strong uppercase">
            MindCare AI
          </p>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-ink">
            温和、可持续的情绪支持
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-muted">
            这是一个支持性对话空间，不提供诊断或治疗，也不替代专业帮助。
          </p>
        </header>
        <div className="rounded-3xl border border-line bg-surface p-6 shadow-[0_24px_60px_-40px_rgba(38,58,52,0.45)] sm:p-7">
          <Outlet />
        </div>
        <p className="mt-6 text-center text-xs leading-relaxed text-muted">
          紧急情况请优先联系当地紧急服务或可信任的专业人员。
        </p>
      </div>
    </div>
  );
}
