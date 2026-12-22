/** 全局登录态：只在内存保存用户信息，Token 由 API Client 管理。 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { clearTokens, getAccessToken, getRefreshToken, setTokens } from "../../lib/api/client";
import * as authApi from "./api";
import type { Me } from "./api";

type AuthStatus = "loading" | "authed" | "anon";

type AuthContextValue = {
  status: AuthStatus;
  me: Me | null;
  login: (identifier: string, password: string) => Promise<void>;
  register: (identifier: string, password: string, nickname?: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [me, setMe] = useState<Me | null>(null);

  const loadMe = useCallback(async () => {
    try {
      const profile = await authApi.fetchMe();
      setMe(profile);
      setStatus("authed");
    } catch {
      clearTokens();
      setMe(null);
      setStatus("anon");
    }
  }, []);

  useEffect(() => {
    if (!getAccessToken()) {
      setStatus("anon");
      return;
    }
    void loadMe();
  }, [loadMe]);

  const login = useCallback(async (identifier: string, password: string) => {
    const pair = await authApi.login(identifier, password);
    setTokens(pair.access_token, pair.refresh_token);
    await loadMe();
  }, [loadMe]);

  const register = useCallback(
    async (identifier: string, password: string, nickname?: string) => {
      const pair = await authApi.register(identifier, password, nickname);
      setTokens(pair.access_token, pair.refresh_token);
      await loadMe();
    },
    [loadMe],
  );

  const signOut = useCallback(async () => {
    const refresh = getRefreshToken();
    if (refresh) {
      try {
        await authApi.logout(refresh);
      } catch {
        /* 本地登出不依赖服务端结果 */
      }
    }
    clearTokens();
    setMe(null);
    setStatus("anon");
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({ status, me, login, register, signOut }),
    [status, me, login, register, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth 必须在 AuthProvider 内使用");
  return context;
}
