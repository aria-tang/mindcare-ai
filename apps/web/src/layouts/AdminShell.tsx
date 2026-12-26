/** 管理端布局：左侧治理导航 + 右侧内容区，与用户端 AppShell 完全独立。 */

import { NavLink, Outlet } from "react-router-dom";

import { ADMIN_ROLE_OPTIONS } from "../features/admin/api";
import { useAdminAuth } from "../features/admin/AdminAuthContext";
import { secondaryButton, subtleButton } from "../components/states";

const NAV_GROUPS: { title: string; items: { to: string; label: string; end: boolean }[] }[] = [
  {
    title: "运营",
    items: [
      { to: "/admin", label: "运营概览", end: true },
      { to: "/admin/tasks", label: "任务监控", end: false },
    ],
  },
  {
    title: "用户与安全",
    items: [
      { to: "/admin/users", label: "用户管理", end: false },
      { to: "/admin/conversations", label: "会话巡检", end: false },
      { to: "/admin/audit-logs", label: "审计日志", end: false },
    ],
  },
  {
    title: "内容与工具",
    items: [
      { to: "/admin/knowledge", label: "知识库管理", end: false },
      { to: "/admin/tools", label: "工具库管理", end: false },
      { to: "/admin/tool-reviews", label: "工具审核", end: false },
    ],
  },
  {
    title: "治理配置",
    items: [
      { to: "/admin/admins", label: "后台账号", end: false },
      { to: "/admin/configs", label: "配置版本", end: false },
    ],
  },
];

function roleLabel(role: string): string {
  return ADMIN_ROLE_OPTIONS.find((item) => item.value === role)?.label ?? role;
}

export function AdminShell() {
  const { me, signOut } = useAdminAuth();

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <div className="mx-auto flex max-w-[1440px] flex-col gap-6 px-4 py-6 lg:flex-row lg:gap-8 lg:px-6">
        <aside className="lg:sticky lg:top-6 lg:h-[calc(100vh-3rem)] lg:w-64 lg:shrink-0">
          <div className="flex h-full flex-col rounded-2xl border border-line bg-surface p-4 shadow-[0_1px_2px_rgba(38,58,52,0.04)]">
            <div className="flex items-center gap-2.5">
              <span
                aria-hidden="true"
                className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-soft text-sm font-semibold text-brand-strong"
              >
                A
              </span>
              <div className="min-w-0">
                <p className="text-sm font-semibold tracking-tight text-ink">MindCare Admin</p>
                <p className="text-[11px] text-muted">治理与安全后台</p>
              </div>
            </div>

            <p className="mt-4 rounded-xl bg-canvas px-3 py-2 text-[11px] text-muted">
              {me ? `${me.username} · ${roleLabel(me.role)}` : "—"}
            </p>

            <nav className="mt-4 flex gap-2 overflow-x-auto lg:flex-col lg:gap-4 lg:overflow-visible">
              {NAV_GROUPS.map((group) => (
                <div key={group.title} className="flex shrink-0 flex-col gap-1">
                  <p className="hidden px-3 text-[11px] font-medium tracking-[0.16em] text-muted/80 uppercase lg:block">
                    {group.title}
                  </p>
                  {group.items.map((item) => (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      end={item.end}
                      className={({ isActive }) =>
                        `rounded-lg px-3 py-2 text-sm whitespace-nowrap transition-colors ${
                          isActive
                            ? "bg-brand-soft font-medium text-brand-strong"
                            : "text-muted hover:bg-canvas hover:text-ink"
                        }`
                      }
                    >
                      {item.label}
                    </NavLink>
                  ))}
                </div>
              ))}
            </nav>

            <div className="mt-auto flex items-center justify-between gap-2 border-t border-line pt-4">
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
            <p className="mt-3 rounded-xl border border-warning/40 bg-warning-soft px-3 py-2 text-xs text-warning-strong">
              该账号仍使用初始密码，请尽快修改后再执行治理操作。
            </p>
          ) : null}
        </aside>

        <main className="min-w-0 flex-1 space-y-6">
          <div className="flex items-center justify-between gap-3 rounded-xl border border-line bg-surface px-4 py-2.5 text-xs lg:hidden">
            <span className="text-muted">
              {me ? `${me.username} · ${roleLabel(me.role)}` : "—"}
            </span>
            <span className="flex items-center gap-2">
              <NavLink to="/home" className={subtleButton}>
                用户端
              </NavLink>
              <button type="button" className={subtleButton} onClick={() => void signOut()}>
                退出
              </button>
            </span>
          </div>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
