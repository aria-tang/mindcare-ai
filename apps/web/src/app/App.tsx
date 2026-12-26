import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { Providers } from "./providers";
import { AdminRoute } from "./AdminRoute";
import { ProtectedRoute } from "./route-guards";
import { AdminAuthProvider } from "../features/admin/AdminAuthContext";
import { AdminShell } from "../layouts/AdminShell";
import { AppShell } from "../layouts/AppShell";
import { AuthLayout } from "../layouts/AuthLayout";
import { AdminAdminsPage } from "../pages/admin/AdminAdminsPage";
import { AdminAuditLogsPage } from "../pages/admin/AdminAuditLogsPage";
import { AdminConfigsPage } from "../pages/admin/AdminConfigsPage";
import { AdminConversationsPage } from "../pages/admin/AdminConversationsPage";
import { AdminKnowledgePage } from "../pages/admin/AdminKnowledgePage";
import { AdminLoginPage } from "../pages/admin/AdminLoginPage";
import { AdminOverviewPage } from "../pages/admin/AdminOverviewPage";
import { AdminTasksPage } from "../pages/admin/AdminTasksPage";
import { AdminToolReviewsPage } from "../pages/admin/AdminToolReviewsPage";
import { AdminToolsPage } from "../pages/admin/AdminToolsPage";
import { AdminUsersPage } from "../pages/admin/AdminUsersPage";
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
      <AdminAuthProvider>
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

            <Route path="/admin/login" element={<AdminLoginPage />} />
            <Route element={<AdminRoute />}>
              <Route path="/admin" element={<AdminShell />}>
                <Route index element={<AdminOverviewPage />} />
                <Route path="tasks" element={<AdminTasksPage />} />
                <Route path="users" element={<AdminUsersPage />} />
                <Route path="conversations" element={<AdminConversationsPage />} />
                <Route path="audit-logs" element={<AdminAuditLogsPage />} />
                <Route path="admins" element={<AdminAdminsPage />} />
                <Route path="configs" element={<AdminConfigsPage />} />
                <Route path="knowledge" element={<AdminKnowledgePage />} />
                <Route path="tools" element={<AdminToolsPage />} />
                <Route path="tool-reviews" element={<AdminToolReviewsPage />} />
              </Route>
            </Route>

            <Route path="*" element={<Navigate to="/home" replace />} />
          </Routes>
        </BrowserRouter>
      </AdminAuthProvider>
    </Providers>
  );
}
