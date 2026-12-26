/** 管理端登录：独立入口，不占用用户端登录态（token 与续期端点均分离）。 */

import { useState } from "react";
import { Navigate } from "react-router-dom";

import { useAdminAuth } from "../../features/admin/AdminAuthContext";
import { normalizeError } from "../../lib/errors";
import { FormField, Notice, inputClass, primaryButton } from "../../components/states";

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
        <p className="text-[11px] font-medium tracking-[0.24em] text-brand-strong uppercase">
          MindCare Admin
        </p>
        <h1 className="mt-2 text-xl font-semibold tracking-tight text-ink">治理后台登录</h1>
        <p className="mt-1 text-xs leading-relaxed text-muted">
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
          <div className="mt-4">
            <Notice tone="error">{error}</Notice>
          </div>
        ) : null}

        <button type="submit" className={`${primaryButton} mt-6 w-full`} disabled={busy}>
          {busy ? "登录中…" : "登录"}
        </button>
      </form>
    </div>
  );
}
