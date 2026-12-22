import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "../../features/auth/AuthContext";
import { normalizeError } from "../../lib/errors";

type LocationState = { returnTo?: string } | null;

function safeReturnTo(value: string | undefined): string {
  if (!value) return "/home";
  if (!value.startsWith("/") || value.startsWith("//")) return "/home";
  return value;
}

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const returnTo = safeReturnTo((location.state as LocationState)?.returnTo);

  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const onSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(identifier.trim(), password);
      navigate(returnTo, { replace: true });
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={onSubmit} className="space-y-5" noValidate>
      <div>
        <label htmlFor="identifier" className="text-sm font-medium text-ink">
          手机号或邮箱
        </label>
        <input
          id="identifier"
          name="identifier"
          autoComplete="username"
          value={identifier}
          onChange={(event) => setIdentifier(event.target.value)}
          required
          className="mt-2 w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-ink placeholder:text-muted/60"
          placeholder="请输入登录账号"
        />
      </div>
      <div>
        <label htmlFor="password" className="text-sm font-medium text-ink">
          密码
        </label>
        <input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
          className="mt-2 w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-ink"
          placeholder="至少 8 位"
        />
      </div>
      {error ? (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </p>
      ) : null}
      <button
        type="submit"
        disabled={submitting}
        className="w-full rounded-lg bg-brand px-4 py-2.5 text-sm font-medium text-white transition-opacity disabled:opacity-60"
      >
        {submitting ? "正在登录…" : "登录"}
      </button>
      <p className="text-center text-sm text-muted">
        还没有账号？
        <Link to="/register" className="ml-1 text-brand underline-offset-4 hover:underline">
          创建账号
        </Link>
      </p>
    </form>
  );
}
