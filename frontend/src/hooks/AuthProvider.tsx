import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { AuthContext, type AuthContextValue, type OperatorSession } from "@/hooks/auth-context";
import { opsApi } from "@/lib/api";

export function AuthProvider({
  children,
  initialSession = null,
}: {
  children: ReactNode;
  initialSession?: OperatorSession | null;
}) {
  // Raw bearer tokens are never persisted to localStorage/sessionStorage;
  // browser refreshes restore sessions cleanly via the backend HttpOnly HMAC cookie.
  const [session, setSession] = useState<OperatorSession | null>(initialSession);
  const [isCheckingSession, setIsCheckingSession] = useState<boolean>(initialSession === null);

  useEffect(() => {
    if (initialSession !== null) {
      setIsCheckingSession(false);
      return;
    }
    let active = true;
    opsApi
      .getOpsSession()
      .then((res) => {
        if (!active) return;
        if (res?.authenticated && res.operator_id) {
          setSession({
            operatorId: res.operator_id,
            token: "__cookie_session__",
            role: res.role === "reviewer" ? "reviewer" : "operator",
          });
        }
      })
      .catch(() => {
        // No active session cookie; show sign-in view
      })
      .finally(() => {
        if (active) setIsCheckingSession(false);
      });
    return () => {
      active = false;
    };
  }, [initialSession]);

  const signIn = useCallback(async (operatorId: string, token: string) => {
    const cleanOperator = operatorId.trim();
    const cleanToken = token.trim();
    if (!cleanOperator || !cleanToken) {
      return;
    }
    const res = await opsApi.createOpsSession(cleanOperator, cleanToken);
    const usesCookie = Boolean(res?.authenticated && res?.operator_id);
    setSession({
      operatorId: usesCookie && res.operator_id ? res.operator_id : cleanOperator,
      token: usesCookie ? "__cookie_session__" : cleanToken,
      role: res?.role === "reviewer" ? "reviewer" : "operator",
    });
  }, []);

  const signInAsReviewer = useCallback(async () => {
    const res = await opsApi.createReviewerDemoSession();
    if (res?.authenticated && res.operator_id) {
      setSession({
        operatorId: res.operator_id,
        token: "__cookie_session__",
        role: "reviewer",
      });
    }
  }, []);

  const signOut = useCallback(() => {
    setSession(null);
    opsApi.deleteOpsSession().catch(() => undefined);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      isAuthenticated: Boolean(session?.operatorId && session?.token),
      isCheckingSession,
      signIn,
      signInAsReviewer,
      signOut,
    }),
    [session, isCheckingSession, signIn, signInAsReviewer, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
