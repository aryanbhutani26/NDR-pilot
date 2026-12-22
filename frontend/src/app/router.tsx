import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppLayout } from "@/components/layout/AppLayout";
import { OperatorSignInView } from "@/components/layout/OperatorSignInView";
import { AnalyticsPage } from "@/features/analytics/AnalyticsPage";
import { ConversationDetailPage } from "@/features/conversations/ConversationDetailPage";
import { ConversationsPage } from "@/features/conversations/ConversationsPage";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { ShipmentDetailPage } from "@/features/shipments/ShipmentDetailPage";
import { ShipmentsPage } from "@/features/shipments/ShipmentsPage";
import { WorkersHealthPage } from "@/features/workers/WorkersHealthPage";
import { useAuth } from "@/hooks/useAuth";

export function AppRoutes() {
  const { isAuthenticated, isCheckingSession } = useAuth();

  if (isCheckingSession) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-100 text-sm text-slate-600">
        Restoring operator session...
      </div>
    );
  }

  if (!isAuthenticated) {
    return <OperatorSignInView />;
  }

  return (
    <Routes>
      <Route element={<AppLayout />}>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/shipments" element={<ShipmentsPage />} />
        <Route path="/shipments/:awb" element={<ShipmentDetailPage />} />
        <Route path="/conversations" element={<ConversationsPage />} />
        <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
        <Route path="/analytics" element={<AnalyticsPage />} />
        <Route path="/workers" element={<WorkersHealthPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}

export function AppRouter() {
  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  );
}
