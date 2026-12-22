import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { Providers } from "./providers";
import { ProtectedRoute } from "./route-guards";
import { AppShell } from "../layouts/AppShell";
import { AuthLayout } from "../layouts/AuthLayout";
import { LoginPage } from "../pages/auth/LoginPage";
import { RegisterPage } from "../pages/auth/RegisterPage";
import { CareSettingsPage } from "../pages/care/CareSettingsPage";
import { ChatListPage } from "../pages/chat/ChatListPage";
import { ChatSessionPage } from "../pages/chat/ChatSessionPage";
import { EmotionJournalPage } from "../pages/emotions/EmotionJournalPage";
import { GrowthDetailPage } from "../pages/growth/GrowthDetailPage";
import { GrowthListPage } from "../pages/growth/GrowthListPage";
import { HomePage } from "../pages/home/HomePage";
import { MemoryPage } from "../pages/memory/MemoryPage";
import { PracticeDetailPage } from "../pages/practice/PracticeDetailPage";
import { PracticeListPage } from "../pages/practice/PracticeListPage";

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
              <Route path="/emotions" element={<EmotionJournalPage />} />
              <Route path="/practice" element={<PracticeListPage />} />
              <Route path="/practice/:toolId" element={<PracticeDetailPage />} />
              <Route path="/growth" element={<GrowthListPage />} />
              <Route path="/growth/:goalId" element={<GrowthDetailPage />} />
              <Route path="/memory" element={<MemoryPage />} />
              <Route path="/care" element={<CareSettingsPage />} />
            </Route>
          </Route>
          <Route path="*" element={<Navigate to="/home" replace />} />
        </Routes>
      </BrowserRouter>
    </Providers>
  );
}
