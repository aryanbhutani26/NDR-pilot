import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CheckCircle2, XCircle } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { ErrorState, LoadingState } from "@/components/shared/QueryStates";
import { ConversationStateBadge, ShipmentStatusBadge } from "@/components/shared/StatusBadge";
import { TimelinePanel } from "@/components/shared/TimelinePanel";
import { TmsOperationsTable } from "@/components/shared/TmsOperationsTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Alert, ConfirmDialog } from "@/components/ui/dialog";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import { LANGUAGE_LABELS, REASON_LABELS } from "@/lib/constants";
import { formatINR, formatISTDateTime } from "@/lib/formatters";

export function ShipmentDetailPage() {
  const { awb = "" } = useParams<{ awb: string }>();
  const { session } = useAuth();
  const token = session?.token ?? "";
  const queryClient = useQueryClient();

  const [confirmOutcome, setConfirmOutcome] = useState<boolean | null>(null);
  const [outcomeFeedback, setOutcomeFeedback] = useState<string | null>(null);

  const detailQuery = useQuery({
    queryKey: ["ops-shipment-detail", awb],
    queryFn: () => opsApi.getShipmentDetail(token, awb),
    enabled: Boolean(token && awb),
  });

  const outcomeMutation = useMutation({
    mutationFn: (delivered: boolean) => opsApi.recordDeliveryOutcome(token, awb, delivered),
    onSuccess: async (updated) => {
      setConfirmOutcome(null);
      setOutcomeFeedback(
        updated.current_status === "DELIVERED_RESCUED"
          ? "Confirmed as DELIVERED_RESCUED."
          : "Confirmed as RTO_CONFIRMED.",
      );
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["ops-shipment-detail", awb] }),
        queryClient.invalidateQueries({ queryKey: ["ops-shipments"] }),
        queryClient.invalidateQueries({ queryKey: ["ops-metrics"] }),
      ]);
    },
  });

  if (detailQuery.isLoading) {
    return <LoadingState label={`Loading shipment ${awb}...`} />;
  }
  if (detailQuery.isError) {
    return <ErrorState error={detailQuery.error} onRetry={() => detailQuery.refetch()} />;
  }
  const data = detailQuery.data;
  if (!data) return null;

  const { shipment, operations, timeline, conversations } = data;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Link
            to="/shipments"
            className="inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to Shipments
          </Link>
          <h1 className="font-mono text-lg font-semibold text-slate-900">{shipment.awb}</h1>
          <ShipmentStatusBadge status={shipment.current_status} />
        </div>

        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="primary"
            disabled={shipment.current_status === "DELIVERED_RESCUED" || outcomeMutation.isPending}
            onClick={() => setConfirmOutcome(true)}
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            Confirm Delivered (Rescued)
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={shipment.current_status === "RTO_CONFIRMED" || outcomeMutation.isPending}
            onClick={() => setConfirmOutcome(false)}
          >
            <XCircle className="h-3.5 w-3.5" />
            Mark Reattempt Failed (RTO)
          </Button>
        </div>
      </div>

      {outcomeFeedback ? (
        <Alert tone="success" title="Delivery Outcome Recorded">
          {outcomeFeedback}
        </Alert>
      ) : null}

      {outcomeMutation.isError ? (
        <Alert tone="danger" title="Failed to Record Delivery Outcome">
          {outcomeMutation.error instanceof Error
            ? outcomeMutation.error.message
            : "Unknown error"}
        </Alert>
      ) : null}

      {/* Metadata Cards */}
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        <Card>
          <CardHeader title="Shipment & Customer Context" />
          <CardContent className="space-y-2 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-500">Brand</span>
              <span className="font-medium text-slate-900">{shipment.brand}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Payment / COD</span>
              <span className="font-medium text-slate-900">
                {shipment.payment_mode} · {formatINR(shipment.cod_amount)}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Masked Phone</span>
              <span className="font-mono text-slate-900">{shipment.customer_phone_masked}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Preferred Language</span>
              <span className="font-medium text-slate-900">
                {shipment.preferred_language
                  ? (LANGUAGE_LABELS[shipment.preferred_language] ?? shipment.preferred_language)
                  : "Not specified"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">City / Pincode</span>
              <span className="font-medium text-slate-900">
                {shipment.address_city} — {shipment.address_pincode}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Opted Out (STOP)</span>
              <Badge tone={shipment.opted_out ? "danger" : "neutral"}>
                {shipment.opted_out ? "Yes (Suppressed)" : "No"}
              </Badge>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader title="NDR & Reattempt Status" />
          <CardContent className="space-y-2 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-500">Latest NDR Reason</span>
              <span className="font-medium text-slate-900">
                {shipment.latest_reason_code
                  ? (REASON_LABELS[shipment.latest_reason_code] ?? shipment.latest_reason_code)
                  : "—"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Latest Attempt</span>
              <span className="text-slate-900">
                {formatISTDateTime(shipment.latest_attempted_at)}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">30m Contact SLA</span>
              <span className="font-medium text-slate-900">
                {shipment.sla_breached === null
                  ? "Uncontacted"
                  : shipment.sla_breached
                    ? "Breached"
                    : "Met (≤ 30m)"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Scheduled Reattempt</span>
              <span className="font-medium text-slate-900">
                {shipment.reattempt_date
                  ? `${shipment.reattempt_date} (${shipment.reattempt_slot ?? "—"})`
                  : "Not scheduled"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-500">Delivered (Rescued) At</span>
              <span className="font-medium text-emerald-700">
                {formatISTDateTime(shipment.delivered_at)}
              </span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader title="Linked Conversations" />
          <CardContent className="space-y-2 text-xs">
            {conversations.length === 0 ? (
              <p className="text-slate-500">No conversations started for this shipment.</p>
            ) : (
              conversations.map((c) => (
                <div
                  key={c.id}
                  className="flex items-center justify-between rounded border border-slate-200 p-2"
                >
                  <div className="space-y-1">
                    <Link
                      to={`/conversations/${c.id}`}
                      className="font-mono text-xs font-medium text-blue-600 hover:underline"
                    >
                      {c.id.slice(0, 8)}...
                    </Link>
                    <div className="flex items-center gap-1.5">
                      <ConversationStateBadge state={c.state} />
                      {c.human_takeover ? <Badge tone="warning">Takeover</Badge> : null}
                    </div>
                  </div>
                  <span className="text-slate-500">
                    {c.detected_language
                      ? (LANGUAGE_LABELS[c.detected_language] ?? c.detected_language)
                      : "—"}
                  </span>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader
          title="TMS Write-Back Operations"
          description="Idempotent TMS ledger status. Ambiguous writes are never marked verified."
        />
        <CardContent>
          <TmsOperationsTable operations={operations} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader
          title="Shipment Operational Timeline"
          description="Append-only event log in Asia/Kolkata (IST)."
        />
        <CardContent>
          <TimelinePanel events={timeline} />
        </CardContent>
      </Card>

      <ConfirmDialog
        open={confirmOutcome !== null}
        title={
          confirmOutcome
            ? "Confirm Verified Delivery (Rescued)"
            : "Confirm Failed Delivery (RTO)"
        }
        description={
          confirmOutcome
            ? `Mark shipment ${shipment.awb} as DELIVERED_RESCUED? This counts the shipment as an actual rescued delivery (distinct from a scheduled reattempt).`
            : `Mark shipment ${shipment.awb} as RTO_CONFIRMED?`
        }
        confirmLabel={confirmOutcome ? "Confirm Rescued Delivery" : "Confirm RTO"}
        confirmVariant={confirmOutcome ? "primary" : "danger"}
        isPending={outcomeMutation.isPending}
        onConfirm={() => {
          if (confirmOutcome !== null) {
            outcomeMutation.mutate(confirmOutcome);
          }
        }}
        onCancel={() => setConfirmOutcome(null)}
      />
    </div>
  );
}
