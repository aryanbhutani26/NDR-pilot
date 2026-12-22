import { useState, type FormEvent } from "react";
import { Lock, Truck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Alert } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/hooks/useAuth";

const DEV_PREFILL_TOKEN = import.meta.env.VITE_DEV_OPS_TOKEN || "";

export function OperatorSignInView() {
  const { signIn } = useAuth();
  const [operatorId, setOperatorId] = useState("");
  const [token, setToken] = useState(DEV_PREFILL_TOKEN);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!operatorId.trim()) {
      setError("Operator ID is required for audit trails.");
      return;
    }
    if (!token.trim()) {
      setError("Operations API Bearer token is required.");
      return;
    }
    setError(null);
    setIsSubmitting(true);
    try {
      await signIn(operatorId, token);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to verify operations bearer token.",
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-100 p-4">
      <Card className="w-full max-w-md">
        <CardHeader
          title="Dellivery NDR Rescue — Operations Console"
          description="Authenticate your in-memory operator session to access live NDR workflows."
          action={<Truck className="h-5 w-5 text-blue-600" />}
        />
        <CardContent className="space-y-4">
          <Alert tone="info" title="Pilot Authentication Notice">
            Credentials are stored strictly in browser memory and never persisted to localStorage.
            All takeover, release, and reply actions are logged against your Operator ID.
          </Alert>

          {error ? (
            <Alert tone="danger" title="Missing Credentials">
              {error}
            </Alert>
          ) : null}

          <form onSubmit={handleSubmit} className="space-y-3">
            <div>
              <label
                htmlFor="operator-id"
                className="mb-1 block text-xs font-medium text-slate-700"
              >
                Operator ID
              </label>
              <Input
                id="operator-id"
                placeholder="e.g. fatima.ops"
                value={operatorId}
                onChange={(e) => setOperatorId(e.target.value)}
                autoComplete="username"
              />
            </div>

            <div>
              <label
                htmlFor="ops-token"
                className="mb-1 block text-xs font-medium text-slate-700"
              >
                Operations Bearer Token
              </label>
              <Input
                id="ops-token"
                type="password"
                placeholder="Enter OPS_API_TOKEN"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                autoComplete="current-password"
              />
            </div>

            <Button type="submit" className="w-full" disabled={isSubmitting}>
              <Lock className="h-4 w-4" />
              {isSubmitting ? "Signing In..." : "Start Operator Session"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
