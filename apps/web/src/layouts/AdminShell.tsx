/** 管理端布局：左侧治理导航 + 右侧内容区，与用户端 AppShell 完全独立。 */

import { NavLink, Outlet } from "react-router-dom";

import { ADMIN_ROLE_OPTIONS } from "../features/admin/api";
import { useAdminAuth } from "../features/admin/AdminAuthContext";
import { secondaryButton, subtleButton } from "../components/states";

const NAV_ITEMS = [
  { to: "/admin", label: "运营概览", end: true },
  { to: "/admin/users", label: "用户管理", end: false },
  { to: "/admin/conversations", label: "会话巡检", end: false },
  { to: "/admin/audit-logs", label: "审计日志", end: false },
  { to: "/admin/admins", label: "后台账号", end: false },
  { to: "/admin/configs", label: "配置版本", end: false },
];

function roleLabel(role: string): string {
  return ADMIN_ROLE_OPTIONS.find((item) => item.value === role)?.label ?? role;
}

export function AdminShell() {
  const { me, signOut } = useAdminAuth();

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <div className="mx-auto flex max-w-[1440px] flex-col gap-6 px-4 py-6 lg:flex-row">
        <aside className="lg:w-64 lg:shrink-0">
          <div className="rounded-2xl border border-line bg-surface p-4">
            <p className="text-xs tracking-[0.3em] text-brand uppercase">MindCare Admin</p>
            <h1 className="mt-2 text-lg font-semibold">治理后台</h1>
            <p className="mt-1 text-xs text-muted">
              {me ? `${me.username} · ${roleLabel(me.role)}` : "—"}
            </p>

            <nav className="mt-4 flex gap-2 overflow-x-auto lg:flex-col lg:overflow-visible">
              {NAV_ITEMS.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  className={({ isActive }) =>
                    `rounded-lg px-3 py-2 text-sm whitespace-nowrap transition-colors ${
                      isActive ? "bg-brand-soft text-brand" : "text-muted hover:bg-canvas hover:text-ink"
                    }`
                  }
                >
                  {item.label}
                </NavLink>
              ))}
            </nav>

            <div className="mt-4 flex items-center justify-between gap-2 border-t border-line pt-4">
              <NavLink to="/home" className={subtleButton}>
                返回用户端
              </NavLink>
              <button
                type="button"
                className={secondaryButton}
                onClick={() => {
                  void signOut();
                }}
              >
                退出
              </button>
            </div>
          </div>

          {me?.must_change_password ? (
            <p className="mt-3 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
              该账号仍使用初始密码，请尽快修改后再执行治理操作。
            </p>
          ) : null}
        </aside>

        <main className="min-w-0 flex-1 space-y-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
