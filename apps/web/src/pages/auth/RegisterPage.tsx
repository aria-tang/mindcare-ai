import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { useAuth } from "../../features/auth/AuthContext";
import { normalizeError } from "../../lib/errors";

type IdentityType = "phone" | "email";

export function RegisterPage() {
  const { register } = useAuth();
  const navigate = useNavigate();

  const [identityType, setIdentityType] = useState<IdentityType>("phone");
  const [identifier, setIdentifier] = useState("");
  const [nickname, setNickname] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const onSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    if (password.length < 8) {
      setError("密码至少 8 位");
      return;
    }
    setSubmitting(true);
    try {
      await register(identifier.trim(), password, nickname.trim() || undefined);
      navigate("/home", { replace: true });
    } catch (err) {
      setError(normalizeError(err).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={onSubmit} className="space-y-4" noValidate>
      <fieldset>
        <legend className="text-sm font-medium text-ink">注册方式</legend>
        <div className="mt-2 flex gap-2">
          {(["phone", "email"] as IdentityType[]).map((value) => (
            <button
              key={value}
              type="button"
              onClick={() => setIdentityType(value)}
              className={[
                "rounded-lg border px-3 py-1.5 text-sm",
                identityType === value
                  ? "border-brand bg-brand-soft text-brand"
                  : "border-line text-muted",
              ].join(" ")}
            >
              {value === "phone" ? "手机号" : "邮箱"}
            </button>
          ))}
        </div>
      </fieldset>
      <div>
        <label htmlFor="identifier" className="text-sm font-medium text-ink">
          {identityType === "phone" ? "手机号" : "邮箱"}
        </label>
        <input
          id="identifier"
          value={identifier}
          onChange={(event) => setIdentifier(event.target.value)}
          required
          autoComplete={identityType === "phone" ? "tel" : "email"}
          className="mt-2 w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-ink"
          placeholder={identityType === "phone" ? "11 位手机号" : "name@example.com"}
        />
      </div>
      <div>
        <label htmlFor="nickname" className="text-sm font-medium text-ink">
          称呼（可选）
        </label>
        <input
          id="nickname"
          value={nickname}
          onChange={(event) => setNickname(event.target.value)}
          className="mt-2 w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-ink"
          placeholder="希望 AI 怎么称呼你"
        />
      </div>
      <div>
        <label htmlFor="password" className="text-sm font-medium text-ink">
          密码
        </label>
        <input
          id="password"
          type="password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
          autoComplete="new-password"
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
        {submitting ? "正在创建…" : "创建账号"}
      </button>
      <p className="text-center text-sm text-muted">
        已有账号？
        <Link to="/login" className="ml-1 text-brand underline-offset-4 hover:underline">
          去登录
        </Link>
      </p>
    </form>
  );
}
