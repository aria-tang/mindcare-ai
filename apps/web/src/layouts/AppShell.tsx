import { NavLink, Outlet, useNavigate } from "react-router-dom";

import { useAuth } from "../features/auth/AuthContext";

const NAV = [
  { to: "/home", label: "首页", hint: "今天的状态" },
  { to: "/chat", label: "对话", hint: "和 AI 聊聊" },
  { to: "/emotions", label: "情绪日记", hint: "记录与回顾" },
  { to: "/practice", label: "练习中心", hint: "自助练习" },
  { to: "/growth", label: "成长目标", hint: "小步前进" },
  { to: "/memory", label: "我的记忆", hint: "我记住了什么" },
  { to: "/care", label: "关怀设置", hint: "提醒与授权" },
];

export function AppShell() {
  const { me, signOut } = useAuth();
  const navigate = useNavigate();
  const initial = (me?.nickname ?? "我").trim().slice(0, 1).toUpperCase();

  const handleSignOut = async () => {
    await signOut();
    navigate("/login", { replace: true });
  };

  return (
    <div className="flex min-h-full flex-col lg:flex-row">
      <aside className="shrink-0 border-b border-line bg-surface lg:sticky lg:top-0 lg:h-screen lg:w-64 lg:border-r lg:border-b-0">
        <div className="flex h-full flex-col gap-5 px-4 py-4 lg:px-5 lg:py-6">
          <div className="flex items-center gap-2.5">
            <span
              aria-hidden="true"
              className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-soft text-sm font-semibold text-brand-strong"
            >
              M
            </span>
            <div className="min-w-0">
              <p className="text-sm font-semibold tracking-tight text-ink">MindCare AI</p>
              <p className="text-[11px] text-muted">你的日常支持空间</p>
            </div>
          </div>

          <nav aria-label="主导航" className="flex gap-1 overflow-x-auto pb-1 lg:flex-col lg:overflow-visible lg:pb-0">
            {NAV.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  [
                    "group rounded-xl px-3 py-2 text-sm whitespace-nowrap transition-colors",
                    isActive
                      ? "bg-brand-soft font-medium text-brand-strong"
                      : "text-muted hover:bg-canvas hover:text-ink",
                  ].join(" ")
                }
              >
                {item.label}
                <span className="mt-0.5 hidden text-[11px] font-normal text-muted/80 lg:block">
                  {item.hint}
                </span>
              </NavLink>
            ))}
          </nav>

          <p className="mt-auto hidden rounded-xl bg-canvas px-3 py-2.5 text-[11px] leading-relaxed text-muted lg:block">
            MindCare AI 提供日常情绪支持，不做诊断或治疗建议；紧急情况请联系当地专业服务。
          </p>

          <div className="flex items-center justify-between gap-2 border-t border-line pt-3">
            <div className="flex min-w-0 items-center gap-2">
              <span
                aria-hidden="true"
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-brand-soft text-xs font-medium text-brand-strong"
              >
                {initial}
              </span>
              <span className="truncate text-sm text-ink">{me?.nickname ?? "已登录用户"}</span>
            </div>
            <button
              type="button"
              onClick={handleSignOut}
              className="rounded-lg px-2 py-1 text-xs text-muted transition-colors hover:bg-canvas hover:text-ink"
            >
              退出
            </button>
          </div>
        </div>
      </aside>

      <main className="flex min-h-0 flex-1 flex-col">
        <Outlet />
      </main>
    </div>
  );
}
