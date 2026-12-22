import { NavLink, Outlet, useNavigate } from "react-router-dom";

import { useAuth } from "../features/auth/AuthContext";

const NAV = [
  { to: "/home", label: "首页" },
  { to: "/chat", label: "对话" },
];

const UPCOMING = ["情绪记录", "我的记忆", "心理知识", "练习工具", "关怀设置"];

export function AppShell() {
  const { me, signOut } = useAuth();
  const navigate = useNavigate();

  const handleSignOut = async () => {
    await signOut();
    navigate("/login", { replace: true });
  };

  return (
    <div className="flex min-h-full flex-col md:flex-row">
      <aside className="flex shrink-0 flex-col gap-6 border-b border-line bg-surface px-4 py-4 md:w-60 md:border-r md:border-b-0 md:px-5 md:py-6">
        <div>
          <p className="text-[11px] tracking-[0.3em] text-brand uppercase">MindCare AI</p>
          <p className="mt-1 text-sm text-muted">你的日常支持空间</p>
        </div>
        <nav aria-label="主导航" className="flex gap-1 overflow-x-auto md:flex-col">
          {NAV.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              className={({ isActive }) =>
                [
                  "rounded-lg px-3 py-2 text-sm transition-colors",
                  isActive ? "bg-brand-soft text-brand" : "text-ink hover:bg-canvas",
                ].join(" ")
              }
            >
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="hidden text-xs text-muted md:block">
          <p className="mb-2 font-medium text-ink">即将开放</p>
          <ul className="space-y-1">
            {UPCOMING.map((label) => (
              <li key={label} className="text-muted/70">
                {label}
              </li>
            ))}
          </ul>
        </div>
        <div className="mt-auto flex items-center justify-between gap-2 border-t border-line pt-4 text-sm">
          <span className="truncate text-muted">{me?.nickname ?? "已登录用户"}</span>
          <button
            type="button"
            onClick={handleSignOut}
            className="rounded-lg px-2 py-1 text-xs text-muted transition-colors hover:bg-canvas hover:text-ink"
          >
            退出
          </button>
        </div>
      </aside>
      <main className="flex min-h-0 flex-1 flex-col">
        <Outlet />
      </main>
    </div>
  );
}
