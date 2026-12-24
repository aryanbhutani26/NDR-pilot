import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Eye, Lock, ShieldAlert, Truck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Alert } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";

const DEV_PREFILL_TOKEN = import.meta.env.VITE_DEV_OPS_TOKEN || "";

export function OperatorSignInView() {
  const { signIn, signInAsReviewer } = useAuth();
  const [operatorId, setOperatorId] = useState("");
  const [token, setToken] = useState(DEV_PREFILL_TOKEN);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isReviewerSigningIn, setIsReviewerSigningIn] = useState(false);

  const demoQuery = useQuery({
    queryKey: ["reviewer-demo-config"],
    queryFn: opsApi.getReviewerDemoConfig,
    retry: false,
  });
  const demoEnabled = demoQuery.data?.enabled === true;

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

  const handleReviewerDemo = async () => {
    setError(null);
    setIsReviewerSigningIn(true);
    try {
      await signInAsReviewer();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to start reviewer demo session.",
      );
    } finally {
      setIsReviewerSigningIn(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-100 p-4">
      <Card className="w-full max-w-md">
        <CardHeader
          title="Dellivery NDR Rescue — Operations Console"
          description="Authenticate your operator or reviewer session to access live NDR workflows."
          action={<Truck className="h-5 w-5 text-blue-600" />}
        />
        <CardContent className="space-y-4">
          <Alert tone="info" title="Pilot Authentication Notice">
            Sessions use an HttpOnly cookie with no secrets stored in localStorage. All takeover,
            release, and reply actions are logged against your Operator ID.
          </Alert>

          {error ? (
            <Alert tone="danger" title="Authentication Error">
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
                placeholder="e.g. fatima.ops or reviewer.ops"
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
                placeholder="Enter OPS_API_TOKEN or Reviewer Passcode"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                autoComplete="current-password"
              />
            </div>

            <Button
              type="submit"
              className="w-full"
              disabled={isSubmitting || isReviewerSigningIn}
            >
              <Lock className="h-4 w-4" />
              {isSubmitting ? "Signing In..." : "Start Operator Session"}
            </Button>
          </form>

          {demoEnabled ? (
            <div className="space-y-2.5 border-t border-slate-200 pt-4">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                <Eye className="h-3.5 w-3.5 text-blue-600" />
                <span>Hackathon Reviewer Access</span>
              </div>
              <p className="text-[11px] leading-relaxed text-slate-600">
                Sign in directly as <span className="font-mono">{demoQuery.data?.operator_id}</span>{" "}
                to inspect Overview, Shipments, Conversations, Analytics, Workers Health, and test{" "}
                <strong>Human Takeover / Reply / Release</strong>.
              </p>
              <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
                <span>
                  Batch <strong>Sync &amp; Outreach Now</strong> triggers are blocked in Reviewer
                  mode (403) to protect live Gemini/OpenAI LLM quota.
                </span>
              </div>
              <Button
                type="button"
                variant="outline"
                className="w-full"
                disabled={isSubmitting || isReviewerSigningIn}
                onClick={handleReviewerDemo}
              >
                <Eye className="h-4 w-4" />
                {isReviewerSigningIn ? "Starting Reviewer Session..." : "Continue as Reviewer (Demo Mode)"}
              </Button>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
