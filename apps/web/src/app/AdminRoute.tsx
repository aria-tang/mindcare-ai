/** 管理端路由守卫：未登录跳转 /admin/login。 */

import { Navigate, Outlet } from "react-router-dom";

import { useAdminAuth } from "../features/admin/AdminAuthContext";

export function AdminRoute() {
  const { status } = useAdminAuth();

  if (status === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas">
        <p role="status" className="text-sm text-muted">
          正在校验管理端登录状态…
        </p>
      </div>
    );
  }

  if (status === "anonymous") {
    return <Navigate to="/admin/login" replace />;
  }

  return <Outlet />;
}
