import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import {
  adminLogin as requestLogin,
  adminLogout,
  clearAdminSession,
  fetchAdminMe,
  hasAdminSession,
} from "./api";
import type { AdminMe } from "./api";

type AdminAuthStatus = "loading" | "authenticated" | "anonymous";

type AdminAuthValue = {
  status: AdminAuthStatus;
  me: AdminMe | null;
  login: (username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const AdminAuthContext = createContext<AdminAuthValue | null>(null);

export function AdminAuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AdminAuthStatus>("loading");
  const [me, setMe] = useState<AdminMe | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function bootstrap() {
      if (!hasAdminSession()) {
        if (!cancelled) setStatus("anonymous");
        return;
      }
      try {
        const profile = await fetchAdminMe();
        if (cancelled) return;
        setMe(profile);
        setStatus("authenticated");
      } catch {
        if (cancelled) return;
        clearAdminSession();
        setMe(null);
        setStatus("anonymous");
      }
    }
    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    await requestLogin(username, password);
    const profile = await fetchAdminMe();
    setMe(profile);
    setStatus("authenticated");
  }, []);

  const signOut = useCallback(async () => {
    await adminLogout();
    setMe(null);
    setStatus("anonymous");
  }, []);

  const value = useMemo<AdminAuthValue>(
    () => ({ status, me, login, signOut }),
    [status, me, login, signOut],
  );

  return <AdminAuthContext.Provider value={value}>{children}</AdminAuthContext.Provider>;
}

export function useAdminAuth(): AdminAuthValue {
  const context = useContext(AdminAuthContext);
  if (!context) {
    throw new Error("useAdminAuth 必须在 AdminAuthProvider 内使用");
  }
  return context;
}
