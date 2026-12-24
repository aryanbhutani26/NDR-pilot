import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, RefreshCw, ShieldAlert } from "lucide-react";
import { Link } from "react-router-dom";
import { ErrorState, LoadingState } from "@/components/shared/QueryStates";
import { TmsOperationStatusBadge } from "@/components/shared/StatusBadge";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import { DEFAULT_POLL_INTERVAL_MS } from "@/lib/constants";
import { formatISTDateTime } from "@/lib/formatters";

const POLLER_STATUS_TONE: Record<string, BadgeTone> = {
  IDLE: "success",
  RUNNING: "info",
  PAUSED: "warning",
  FAILED: "danger",
  NOT_INITIALIZED: "neutral",
};

export function WorkersHealthPage() {
  const { session } = useAuth();
  const token = session?.token ?? "";
  const isReviewer = session?.role === "reviewer";
  const queryClient = useQueryClient();
  const [opStatusFilter, setOpStatusFilter] = useState<string>("AMBIGUOUS");

  const healthQuery = useQuery({
    queryKey: ["system-health"],
    queryFn: opsApi.getHealth,
    refetchInterval: DEFAULT_POLL_INTERVAL_MS,
  });

  const workerQuery = useQuery({
    queryKey: ["ops-worker-status"],
    queryFn: () => opsApi.getWorkerStatus(token),
    enabled: Boolean(token),
    refetchInterval: DEFAULT_POLL_INTERVAL_MS,
  });

  const runCycleMutation = useMutation({
    mutationFn: () => opsApi.runWorkerCycle(token),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["ops-worker-status"] });
      queryClient.invalidateQueries({ queryKey: ["ops-metrics"] });
      queryClient.invalidateQueries({ queryKey: ["ops-shipments"] });
      queryClient.invalidateQueries({ queryKey: ["ops-conversations"] });
    },
  });

  const opsQuery = useQuery({
    queryKey: ["ops-operations-list", opStatusFilter],
    queryFn: () =>
      opsApi.listOperations(token, {
        status: opStatusFilter || undefined,
        limit: 50,
      }),
    enabled: Boolean(token),
  });

  if (workerQuery.isLoading) {
    return <LoadingState label="Loading worker and system status..." />;
  }
  if (workerQuery.isError) {
    return <ErrorState error={workerQuery.error} onRetry={() => workerQuery.refetch()} />;
  }

  const w = workerQuery.data;
  const h = healthQuery.data;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-slate-900">Workers & System Health</h1>
          <p className="text-xs text-slate-500">
            Displays exact worker checkpoint state, backend dependencies, and unverified TMS
            operations returned by the API.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            disabled={isReviewer || runCycleMutation.isPending}
            title={
              isReviewer
                ? "Blocked in Reviewer Demo Mode to protect live LLM quota"
                : undefined
            }
            onClick={() => runCycleMutation.mutate()}
          >
            <Play className="h-3.5 w-3.5" />
            {runCycleMutation.isPending ? "Running Sync & Outreach..." : "Sync & Outreach Now"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              healthQuery.refetch();
              workerQuery.refetch();
              opsQuery.refetch();
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
        </div>
      </div>

      {isReviewer && (
        <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <span>
            <strong>Access Restricted in Reviewer Mode:</strong> Batch{" "}
            <span className="font-mono">Sync &amp; Outreach Now</span> (
            <span className="font-mono">POST /api/ops/workers/run-once</span>) and{" "}
            <span className="font-mono">POST /api/ops/outreach/run</span> are blocked (403) to
            protect live Gemini/OpenAI LLM quota. Worker checkpoints, TMS ledger visibility, and
            conversation takeover remain enabled.
          </span>
        </div>
      )}

      {runCycleMutation.isError && (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
          Sync failed:{" "}
          {runCycleMutation.error instanceof Error
            ? runCycleMutation.error.message
            : "Unknown error"}
        </div>
      )}

      {runCycleMutation.data && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900">
          Worker cycle completed: ingested {runCycleMutation.data.poller.events_created} new
          NDRs, initiated {runCycleMutation.data.outreach.dispatched_count} outreach jobs, sent{" "}
          {runCycleMutation.data.reminders.reminders_sent} reminders, reconciled{" "}
          {runCycleMutation.data.reconciliation.verified} operations.
        </div>
      )}

      {/* System Dependencies & Poller Checkpoint */}
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader
            title="Backend Dependencies (/health)"
            description="PostgreSQL, Redis, and active integration modes."
          />
          <CardContent className="space-y-2.5 text-xs">
            {healthQuery.isError ? (
              <p className="text-rose-700">Failed to reach /health endpoint.</p>
            ) : h ? (
              <>
                <div className="flex justify-between">
                  <span className="text-slate-500">Overall Status</span>
                  <Badge tone={h.status === "ok" ? "success" : "warning"}>{h.status}</Badge>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">PostgreSQL</span>
                  <Badge tone={h.database === "connected" ? "success" : "danger"}>
                    {h.database}
                  </Badge>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Redis</span>
                  <Badge tone={h.redis === "connected" ? "success" : "danger"}>{h.redis}</Badge>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">TMS Adapter Mode</span>
                  <span className="font-mono font-medium text-slate-900">{h.tms_mode}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">LLM Provider Mode</span>
                  <span className="font-mono font-medium text-slate-900">{h.llm_mode}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Eval API Enabled</span>
                  <span className="font-mono font-medium text-slate-900">
                    {String(h.eval_api_enabled)}
                  </span>
                </div>
              </>
            ) : null}
          </CardContent>
        </Card>

        {w ? (
          <Card>
            <CardHeader
              title="NDR Polling Worker (ndr_poller)"
              description="Checkpoint and queue counts from /api/ops/workers/status."
              action={
                <Badge tone={POLLER_STATUS_TONE[w.poller_status] ?? "neutral"}>
                  {w.poller_status}
                </Badge>
              }
            />
            <CardContent className="space-y-2.5 text-xs">
              <div className="flex justify-between">
                <span className="text-slate-500">Last Completed Page</span>
                <span className="font-mono font-medium text-slate-900">
                  {w.last_completed_page}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Last NDR ID</span>
                <span className="font-mono text-slate-900">{w.last_ndr_id ?? "—"}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Total Events Ingested</span>
                <span className="font-semibold text-slate-900">{w.total_events_ingested}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Last Run Completed At</span>
                <span className="text-slate-900">
                  {formatISTDateTime(w.last_run_completed_at)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Last Error</span>
                <span className="max-w-xs truncate text-rose-700">
                  {w.last_error ?? "None"}
                </span>
              </div>
              <div className="flex justify-between border-t border-slate-100 pt-2">
                <span className="text-slate-500">Ambiguous / Failed TMS Ops</span>
                <span className="font-medium text-slate-900">
                  {w.ambiguous_operations_count} ambiguous · {w.failed_operations_count} failed
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Eligible Pending Reminders</span>
                <span className="font-medium text-slate-900">{w.eligible_reminders_count}</span>
              </div>
            </CardContent>
          </Card>
        ) : null}
      </div>

      {/* TMS Operations Ledger Table */}
      <Card>
        <CardHeader
          title="TMS Operations Ledger"
          description="Inspect ambiguous (unverified) or failed write-back operations."
          action={
            <div className="w-48">
              <Select
                aria-label="Filter operations by status"
                value={opStatusFilter}
                onChange={(e) => setOpStatusFilter(e.target.value)}
              >
                <option value="AMBIGUOUS">Ambiguous (Unverified)</option>
                <option value="FAILED">Failed</option>
                <option value="IN_FLIGHT">In Progress</option>
                <option value="VERIFIED">Verified</option>
                <option value="">All Statuses</option>
              </Select>
            </div>
          }
        />
        <CardContent>
          {opsQuery.isLoading ? (
            <LoadingState label="Loading TMS operations..." />
          ) : opsQuery.isError ? (
            <ErrorState error={opsQuery.error} onRetry={() => opsQuery.refetch()} />
          ) : !opsQuery.data || opsQuery.data.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">
              No TMS operations matching filter &ldquo;{opStatusFilter || "ALL"}&rdquo;.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                <thead className="bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-3 py-2 font-medium">AWB</th>
                    <th className="px-3 py-2 font-medium">Operation Type</th>
                    <th className="px-3 py-2 font-medium">Status</th>
                    <th className="px-3 py-2 font-medium">Operation Ref</th>
                    <th className="px-3 py-2 font-medium">Attempts</th>
                    <th className="px-3 py-2 font-medium">Last Error</th>
                    <th className="px-3 py-2 font-medium">Created At</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {opsQuery.data.map((op) => (
                    <tr key={op.id} className={op.status === "AMBIGUOUS" ? "bg-amber-50/40" : undefined}>
                      <td className="px-3 py-2 font-mono">
                        <Link
                          to={`/shipments/${encodeURIComponent(op.awb)}`}
                          className="font-medium text-blue-600 hover:underline"
                        >
                          {op.awb}
                        </Link>
                      </td>
                      <td className="px-3 py-2 text-slate-800">{op.operation_type}</td>
                      <td className="px-3 py-2">
                        <TmsOperationStatusBadge status={op.status} />
                      </td>
                      <td className="px-3 py-2 font-mono text-[11px] text-slate-700">
                        {op.tms_operation_ref ?? "Unassigned"}
                      </td>
                      <td className="px-3 py-2 text-slate-700">{op.attempt_count}</td>
                      <td className="max-w-xs truncate px-3 py-2 text-rose-700">
                        {op.last_error ?? "—"}
                      </td>
                      <td className="px-3 py-2 text-slate-600">{formatISTDateTime(op.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
