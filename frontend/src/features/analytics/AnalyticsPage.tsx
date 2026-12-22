import { useQuery } from "@tanstack/react-query";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared/QueryStates";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Alert } from "@/components/ui/dialog";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import { LANGUAGE_LABELS, REASON_LABELS } from "@/lib/constants";
import { formatDurationMinutes, formatINR, formatPercent } from "@/lib/formatters";

export function AnalyticsPage() {
  const { session } = useAuth();
  const token = session?.token ?? "";

  const metricsQuery = useQuery({
    queryKey: ["ops-metrics"],
    queryFn: () => opsApi.getMetrics(token),
    enabled: Boolean(token),
  });

  if (metricsQuery.isLoading) {
    return <LoadingState label="Loading pilot analytics..." />;
  }
  if (metricsQuery.isError) {
    return <ErrorState error={metricsQuery.error} onRetry={() => metricsQuery.refetch()} />;
  }
  const m = metricsQuery.data;
  if (!m) {
    return <EmptyState title="No analytics data" description="Metrics endpoint returned empty." />;
  }

  const rateChartData = [
    { metric: "Contact Rate", pct: Number((m.contact_rate * 100).toFixed(1)) },
    { metric: "Response Rate", pct: Number((m.response_rate * 100).toFixed(1)) },
    { metric: "Resolution Rate", pct: Number((m.resolution_rate * 100).toFixed(1)) },
    { metric: "30m SLA Rate", pct: Number((m.sla_within_30m_rate * 100).toFixed(1)) },
    {
      metric: "Delivery Success",
      pct: Number((m.reattempt_delivery_success_rate * 100).toFixed(1)),
    },
    { metric: "RTO Rate", pct: Number((m.rto_rate * 100).toFixed(1)) },
  ];

  const reasonData = Object.entries(m.reason_breakdown ?? {}).map(([code, count]) => ({
    reason: REASON_LABELS[code] ?? code,
    count,
  }));

  const languageData = Object.entries(m.language_breakdown ?? {}).map(([lang, count]) => ({
    language: LANGUAGE_LABELS[lang] ?? lang,
    count,
  }));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">Pilot Analytics</h1>
        <p className="text-xs text-slate-500">
          Metrics computed directly from backend PostgreSQL aggregates. Cost per rescued shipment
          uses confirmed deliveries ({m.rescued_delivered_count}) rather than scheduled reattempts (
          {m.reattempt_scheduled_count}).
        </p>
      </div>

      {m.cost_threshold_exceeded ? (
        <Alert tone="warning" title="Unit Economics Alert">
          Cost per rescued delivery ({formatINR(m.cost_per_rescued_inr)}) exceeds the{" "}
          {formatINR(m.cost_alert_threshold_inr)} pilot threshold.
        </Alert>
      ) : null}

      {/* Metric Summary Grid */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardContent className="p-4">
            <p className="text-xs text-slate-500">Contact & Response</p>
            <p className="mt-1 text-xl font-semibold text-slate-900">
              {formatPercent(m.contact_rate)} / {formatPercent(m.response_rate)}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              {m.contacted_count} contacted · {m.responded_count} responded
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-4">
            <p className="text-xs text-slate-500">Reattempt Success vs Scheduled</p>
            <p className="mt-1 text-xl font-semibold text-emerald-700">
              {formatPercent(m.reattempt_delivery_success_rate)}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              {m.rescued_delivered_count} rescued · {m.reattempt_scheduled_count} scheduled
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-4">
            <p className="text-xs text-slate-500">Human Review & Opt-Outs</p>
            <p className="mt-1 text-xl font-semibold text-slate-900">
              {m.human_review_count} / {m.opted_out_count}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              Median resolution: {formatDurationMinutes(m.median_resolution_minutes)}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-4">
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs text-slate-500">Cost / Actual Rescued</p>
              <Badge tone={m.cost_threshold_exceeded ? "warning" : "success"}>
                Target ≤ {formatINR(m.cost_alert_threshold_inr)}
              </Badge>
            </div>
            <p className="mt-1 text-xl font-semibold text-slate-900">
              {formatINR(m.cost_per_rescued_inr)}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              Actual: {formatINR(m.total_cost_inr)} (LLM:{" "}
              {formatINR(m.llm_cost_inr ?? m.total_cost_inr)} · BSP:{" "}
              {formatINR(m.verified_messaging_cost_inr ?? 0)})
            </p>
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader
            title="Operational Funnel & SLA Rates (%)"
            description="All rates computed from backend counts."
          />
          <CardContent className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={rateChartData} margin={{ top: 10, right: 16, left: 0, bottom: 20 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                <XAxis dataKey="metric" tick={{ fontSize: 11 }} interval={0} angle={-12} textAnchor="end" />
                <YAxis domain={[0, 100]} unit="%" tick={{ fontSize: 11 }} />
                <Tooltip formatter={(val: number) => `${val}%`} />
                <Bar dataKey="pct" name="Rate (%)" fill="#2563eb" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>

        <Card>
          <CardHeader
            title="NDR Reason Distribution"
            description="Distribution across the 5 NDR failure categories."
          />
          <CardContent className="h-72">
            {reasonData.length === 0 ? (
              <p className="pt-20 text-center text-xs text-slate-500">No NDR events recorded.</p>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={reasonData} margin={{ top: 10, right: 16, left: 0, bottom: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="reason" tick={{ fontSize: 11 }} interval={0} angle={-12} textAnchor="end" />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="count" name="Events" fill="#1d4ed8" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader title="Language Performance Volume" />
          <CardContent className="h-64">
            {languageData.length === 0 ? (
              <p className="pt-16 text-center text-xs text-slate-500">No conversations yet.</p>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={languageData} margin={{ top: 10, right: 16, left: 0, bottom: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="language" tick={{ fontSize: 12 }} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="count" name="Conversations" fill="#0f766e" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader title="Backend Contract Coverage Note" />
          <CardContent className="space-y-2 text-xs text-slate-600">
            <p>
              <strong>RTO Rate:</strong> {formatPercent(m.rto_rate)} ({m.rto_count} of{" "}
              {m.total_shipments} shipments)
            </p>
            <p>
              <strong>Cost by Source:</strong>{" "}
              {Object.keys(m.cost_by_source).length === 0
                ? "None recorded"
                : Object.entries(m.cost_by_source)
                    .map(([src, amt]) => `${src}: ${formatINR(amt)}`)
                    .join(" · ")}
            </p>
            <p className="pt-2 text-slate-500">
              Daily trend series (e.g., daily RTO reduction and daily cost/rescue) require adding a
              time-bucketed endpoint in a future phase and are intentionally not fabricated here.
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
