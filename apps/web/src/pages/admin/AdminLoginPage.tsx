/** 管理端登录：独立入口，不占用用户端登录态（token 与续期端点均分离）。 */

import { useState } from "react";
import { Navigate } from "react-router-dom";

import { useAdminAuth } from "../../features/admin/AdminAuthContext";
import { normalizeError } from "../../lib/errors";
import { FormField, inputClass, primaryButton } from "../../components/states";

export function AdminLoginPage() {
  const { status, login } = useAdminAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (status === "authenticated") {
    return <Navigate to="/admin" replace />;
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4">
      <form
        className="w-full max-w-sm rounded-2xl border border-line bg-surface p-6"
        onSubmit={async (event) => {
          event.preventDefault();
          setBusy(true);
          setError(null);
          try {
            await login(username.trim(), password);
          } catch (cause) {
            setError(normalizeError(cause).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <p className="text-xs tracking-[0.3em] text-brand uppercase">MindCare Admin</p>
        <h1 className="mt-2 text-xl font-semibold">治理后台登录</h1>
        <p className="mt-1 text-xs text-muted">
          仅限已授权后台账号。所有治理操作都会写入审计日志。
        </p>

        <div className="mt-6 space-y-4">
          <FormField label="账号">
            <input
              className={inputClass}
              value={username}
              autoComplete="username"
              onChange={(event) => setUsername(event.target.value)}
              required
            />
          </FormField>
          <FormField label="密码">
            <input
              className={inputClass}
              type="password"
              value={password}
              autoComplete="current-password"
              onChange={(event) => setPassword(event.target.value)}
              required
            />
          </FormField>
        </div>

        {error ? (
          <p role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
            {error}
          </p>
        ) : null}

        <button type="submit" className={`${primaryButton} mt-6 w-full`} disabled={busy}>
          {busy ? "登录中…" : "登录"}
        </button>
      </form>
    </div>
  );
}
