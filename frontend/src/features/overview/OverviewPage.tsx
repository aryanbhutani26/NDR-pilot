import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared/QueryStates";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Alert } from "@/components/ui/dialog";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import { DEFAULT_POLL_INTERVAL_MS, LANGUAGE_LABELS, REASON_LABELS } from "@/lib/constants";
import { formatDurationMinutes, formatINR, formatPercent } from "@/lib/formatters";

function KpiCard({
  label,
  value,
  hint,
  badge,
}: {
  label: string;
  value: string | number;
  hint?: string;
  badge?: { text: string; tone: "neutral" | "info" | "success" | "warning" | "danger" };
}) {
  return (
    <Card>
      <CardContent className="p-4">
        <div className="flex items-start justify-between gap-2">
          <p className="text-xs font-medium text-slate-500">{label}</p>
          {badge ? <Badge tone={badge.tone}>{badge.text}</Badge> : null}
        </div>
        <p className="mt-2 text-2xl font-semibold tracking-tight text-slate-900">{value}</p>
        {hint ? <p className="mt-1 text-xs text-slate-500">{hint}</p> : null}
      </CardContent>
    </Card>
  );
}

export function OverviewPage() {
  const { session } = useAuth();
  const token = session?.token ?? "";

  const metricsQuery = useQuery({
    queryKey: ["ops-metrics"],
    queryFn: () => opsApi.getMetrics(token),
    enabled: Boolean(token),
    refetchInterval: DEFAULT_POLL_INTERVAL_MS,
  });

  if (metricsQuery.isLoading) {
    return <LoadingState label="Loading overview metrics..." />;
  }
  if (metricsQuery.isError) {
    return <ErrorState error={metricsQuery.error} onRetry={() => metricsQuery.refetch()} />;
  }
  const m = metricsQuery.data;
  if (!m) {
    return <EmptyState title="No metrics available" description="Backend returned an empty payload." />;
  }

  const outcomeComparisonData = [
    { name: "Reattempts Scheduled", count: m.reattempt_scheduled_count, fill: "#2563eb" },
    { name: "Verified Rescued", count: m.rescued_delivered_count, fill: "#059669" },
    { name: "RTO Confirmed", count: m.rto_count, fill: "#e11d48" },
    { name: "Human Review", count: m.human_review_count, fill: "#d97706" },
    { name: "Opt-Outs (STOP)", count: m.opted_out_count, fill: "#64748b" },
  ];

  const reasonData = Object.entries(m.reason_breakdown ?? {}).map(([code, count]) => ({
    name: REASON_LABELS[code] ?? code,
    count,
  }));

  const languageData = Object.entries(m.language_breakdown ?? {}).map(([lang, count]) => ({
    name: LANGUAGE_LABELS[lang] ?? lang,
    count,
  }));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-slate-900">Operations Overview</h1>
          <p className="text-xs text-slate-500">
            Live NDR recovery metrics. Scheduled reattempts are tracked separately from verified
            deliveries.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => metricsQuery.refetch()}
          disabled={metricsQuery.isFetching}
        >
          <RefreshCw className={`h-3.5 w-3.5 ${metricsQuery.isFetching ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {m.cost_threshold_exceeded ? (
        <Alert tone="warning" title="Cost Per Rescued Shipment Exceeds Threshold">
          Current cost per rescued delivery is {formatINR(m.cost_per_rescued_inr)}, above the{" "}
          {formatINR(m.cost_alert_threshold_inr)} alert threshold.
        </Alert>
      ) : null}

      {m.ambiguous_operations_count > 0 || m.failed_operations_count > 0 ? (
        <Alert tone="warning" title="TMS Operations Requiring Attention">
          {m.ambiguous_operations_count} ambiguous (unverified) and {m.failed_operations_count}{" "}
          failed TMS operations detected. Review them under Workers / Health or individual
          shipments before confirming customer outcomes.
        </Alert>
      ) : null}

      {/* Primary KPI Grid */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <KpiCard
          label="Total NDR Shipments"
          value={m.total_shipments}
          hint={`${m.total_ndr_events} total NDR events`}
        />
        <KpiCard
          label="Contacted Customers"
          value={m.contacted_count}
          hint={`Contact rate: ${formatPercent(m.contact_rate)} · 30m SLA: ${formatPercent(m.sla_within_30m_rate)}`}
        />
        <KpiCard
          label="Resolved Conversations"
          value={m.resolved_count}
          hint={`${m.responded_count} responded (${formatPercent(m.response_rate)})`}
        />
        <KpiCard
          label="Reattempts Scheduled"
          value={m.reattempt_scheduled_count}
          badge={{ text: "Scheduled Only", tone: "info" }}
          hint="Not yet confirmed delivered"
        />
        <KpiCard
          label="Verified Successful Deliveries"
          value={m.rescued_delivered_count}
          badge={{ text: "Actual Rescues", tone: "success" }}
          hint={`Delivery success: ${formatPercent(m.reattempt_delivery_success_rate)}`}
        />
        <KpiCard
          label="Human Review Cases"
          value={m.human_review_count}
          badge={{
            text: m.human_review_count > 0 ? "Needs Ops" : "Clear",
            tone: m.human_review_count > 0 ? "warning" : "neutral",
          }}
          hint={`Opt-outs (STOP): ${m.opted_out_count}`}
        />
        <KpiCard
          label="Ambiguous / Failed TMS Ops"
          value={`${m.ambiguous_operations_count} / ${m.failed_operations_count}`}
          badge={{
            text: m.ambiguous_operations_count > 0 ? "Unverified" : "Healthy",
            tone: m.ambiguous_operations_count > 0 ? "warning" : "success",
          }}
          hint={`RTO rate: ${formatPercent(m.rto_rate)} (${m.rto_count} RTO)`}
        />
        <KpiCard
          label="Cost Per Rescued Delivery"
          value={formatINR(m.cost_per_rescued_inr)}
          hint={`Actual: ${formatINR(m.total_cost_inr)} (LLM: ${formatINR(m.llm_cost_inr ?? m.total_cost_inr)} · BSP: ${formatINR(m.verified_messaging_cost_inr ?? 0)})${Number(m.simulated_db_only_cost_inr ?? 0) > 0 ? ` · DB-only ref: ${formatINR(m.simulated_db_only_cost_inr)}` : ""} · Median: ${formatDurationMinutes(m.median_resolution_minutes)}`}
        />
      </div>

      {/* Charts */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader
            title="Reattempts Scheduled vs. Verified Rescued & Outcomes"
            description="Scheduled reattempts and confirmed rescued deliveries are kept strictly distinct."
          />
          <CardContent className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={outcomeComparisonData} margin={{ top: 10, right: 16, left: 0, bottom: 20 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} angle={-12} textAnchor="end" />
                <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                <Tooltip />
                <Bar dataKey="count" name="Shipments / Cases" radius={[4, 4, 0, 0]}>
                  {outcomeComparisonData.map((entry) => (
                    <Cell key={entry.name} fill={entry.fill} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>

        <Card>
          <CardHeader
            title="NDR Volume by Reason Category"
            description="Breakdown from ingested NDR events."
          />
          <CardContent className="h-72">
            {reasonData.length === 0 ? (
              <p className="pt-20 text-center text-xs text-slate-500">No NDR events ingested yet.</p>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={reasonData} margin={{ top: 10, right: 16, left: 0, bottom: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} angle={-12} textAnchor="end" />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="count" name="NDR Events" fill="#2563eb" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader
            title="Conversations by Detected Language"
            description="Customer reply/outreach language distribution."
          />
          <CardContent className="h-64">
            {languageData.length === 0 ? (
              <p className="pt-16 text-center text-xs text-slate-500">No conversations started yet.</p>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={languageData} margin={{ top: 10, right: 16, left: 0, bottom: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="count" name="Conversations" fill="#1d4ed8" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader
            title="Cost Accounting by Provider Source"
            description={`Alert threshold: ${formatINR(m.cost_alert_threshold_inr)} per rescued shipment.`}
          />
          <CardContent className="space-y-3">
            {Object.keys(m.cost_by_source).length === 0 ? (
              <p className="py-8 text-center text-xs text-slate-500">No cost entries recorded yet.</p>
            ) : (
              <div className="space-y-2">
                {Object.entries(m.cost_by_source).map(([source, amount]) => (
                  <div
                    key={source}
                    className="flex items-center justify-between rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-sm"
                  >
                    <span className="font-medium capitalize text-slate-700">{source} provider</span>
                    <span className="font-mono font-semibold text-slate-900">
                      {formatINR(amount)}
                    </span>
                  </div>
                ))}
              </div>
            )}
            <p className="text-xs text-slate-500">
              Time-series cost/rescue trend charts are not displayed because `/api/ops/metrics`
              currently returns aggregate totals rather than daily series.
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
