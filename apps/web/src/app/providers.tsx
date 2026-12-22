import type { ReactNode } from "react";

import { AuthProvider } from "../features/auth/AuthContext";

/** 全局 Provider 装配点：后续可在此叠加查询缓存、主题等。 */
export function Providers({ children }: { children: ReactNode }) {
  return <AuthProvider>{children}</AuthProvider>;
}
