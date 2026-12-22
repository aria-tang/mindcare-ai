import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { Providers } from "./providers";
import { ProtectedRoute } from "./route-guards";
import { AppShell } from "../layouts/AppShell";
import { AuthLayout } from "../layouts/AuthLayout";
import { LoginPage } from "../pages/auth/LoginPage";
import { RegisterPage } from "../pages/auth/RegisterPage";
import { ChatListPage } from "../pages/chat/ChatListPage";
import { ChatSessionPage } from "../pages/chat/ChatSessionPage";
import { HomePage } from "../pages/home/HomePage";

export function App() {
  return (
    <Providers>
      <BrowserRouter>
        <Routes>
          <Route element={<AuthLayout />}>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/register" element={<RegisterPage />} />
          </Route>
          <Route element={<ProtectedRoute />}>
            <Route element={<AppShell />}>
              <Route path="/home" element={<HomePage />} />
              <Route path="/chat" element={<ChatListPage />} />
              <Route path="/chat/:conversationId" element={<ChatSessionPage />} />
            </Route>
          </Route>
          <Route path="*" element={<Navigate to="/home" replace />} />
        </Routes>
      </BrowserRouter>
    </Providers>
  );
}
