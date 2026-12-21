import { useCallback, useMemo, useState, type ReactNode } from "react";
import { AuthContext, type AuthContextValue, type OperatorSession } from "@/hooks/auth-context";

export function AuthProvider({
  children,
  initialSession = null,
}: {
  children: ReactNode;
  initialSession?: OperatorSession | null;
}) {
  // Operator credentials remain in memory only; never persisted to localStorage or sessionStorage.
  const [session, setSession] = useState<OperatorSession | null>(initialSession);

  const signIn = useCallback((operatorId: string, token: string) => {
    const cleanOperator = operatorId.trim();
    const cleanToken = token.trim();
    if (!cleanOperator || !cleanToken) {
      return;
    }
    setSession({ operatorId: cleanOperator, token: cleanToken });
  }, []);

  const signOut = useCallback(() => {
    setSession(null);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      isAuthenticated: Boolean(session?.operatorId && session?.token),
      signIn,
      signOut,
    }),
    [session, signIn, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
