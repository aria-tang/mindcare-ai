import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { FormField, Notice, inputClass, primaryButton } from "../../components/states";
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
        <legend className="text-sm text-ink">注册方式</legend>
        <div className="mt-1.5 flex gap-2">
          {(["phone", "email"] as IdentityType[]).map((value) => (
            <button
              key={value}
              type="button"
              onClick={() => setIdentityType(value)}
              className={[
                "rounded-lg border px-3 py-1.5 text-sm transition-colors",
                identityType === value
                  ? "border-brand bg-brand-soft font-medium text-brand-strong"
                  : "border-line text-muted hover:border-brand/50 hover:text-ink",
              ].join(" ")}
            >
              {value === "phone" ? "手机号" : "邮箱"}
            </button>
          ))}
        </div>
      </fieldset>
      <FormField label={identityType === "phone" ? "手机号" : "邮箱"}>
        <input
          id="identifier"
          value={identifier}
          onChange={(event) => setIdentifier(event.target.value)}
          required
          autoComplete={identityType === "phone" ? "tel" : "email"}
          className={inputClass}
          placeholder={identityType === "phone" ? "11 位手机号" : "name@example.com"}
        />
      </FormField>
      <FormField label="称呼" hint="可选">
        <input
          id="nickname"
          value={nickname}
          onChange={(event) => setNickname(event.target.value)}
          className={inputClass}
          placeholder="希望 AI 怎么称呼你"
        />
      </FormField>
      <FormField label="密码" hint="至少 8 位">
        <input
          id="password"
          type="password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
          autoComplete="new-password"
          className={inputClass}
          placeholder="至少 8 位"
        />
      </FormField>
      {error ? <Notice tone="error">{error}</Notice> : null}
      <button type="submit" disabled={submitting} className={`${primaryButton} w-full py-2.5`}>
        {submitting ? "正在创建…" : "创建账号"}
      </button>
      <p className="text-center text-sm text-muted">
        已有账号？
        <Link to="/login" className="ml-1 text-brand-strong underline-offset-4 hover:underline">
          去登录
        </Link>
      </p>
    </form>
  );
}
