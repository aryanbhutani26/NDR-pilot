import { createContext, useContext } from "react";

export interface OperatorSession {
  operatorId: string;
  token: string;
}

export interface AuthContextValue {
  session: OperatorSession | null;
  isAuthenticated: boolean;
  signIn: (operatorId: string, token: string) => void;
  signOut: () => void;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
