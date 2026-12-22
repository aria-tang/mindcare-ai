import { Navigate, Outlet } from "react-router-dom";

import { useAuth } from "../features/auth/AuthContext";

/** 匿名页布局：登录/注册共用的居中卡片。 */
export function AuthLayout() {
  const { status } = useAuth();
  if (status === "authed") return <Navigate to="/home" replace />;

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-10">
      <div className="w-full max-w-md">
        <header className="mb-8 text-center">
          <p className="text-xs tracking-[0.3em] text-brand uppercase">MindCare AI</p>
          <h1 className="mt-3 text-2xl font-semibold text-ink">温和、可持续的情绪支持</h1>
          <p className="mt-2 text-sm text-muted">
            这是一个支持性对话空间，不提供诊断或治疗，也不替代专业帮助。
          </p>
        </header>
        <div className="rounded-2xl border border-line bg-surface p-6 shadow-[0_20px_60px_-40px_rgba(31,42,40,0.45)]">
          <Outlet />
        </div>
      </div>
    </div>
  );
}
