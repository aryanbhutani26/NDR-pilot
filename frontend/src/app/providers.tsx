import { useState, type ReactNode } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { AuthProvider } from "@/hooks/AuthProvider";
import type { OperatorSession } from "@/hooks/auth-context";
import { createAppQueryClient } from "@/lib/query-client";

export function AppProviders({
  children,
  initialSession = null,
}: {
  children: ReactNode;
  initialSession?: OperatorSession | null;
}) {
  const [queryClient] = useState(() => createAppQueryClient());

  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider initialSession={initialSession}>{children}</AuthProvider>
    </QueryClientProvider>
  );
}
