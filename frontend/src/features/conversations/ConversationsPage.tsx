import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Search, UserCheck, X } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PaginationControls,
} from "@/components/shared/QueryStates";
import { ConversationStateBadge } from "@/components/shared/StatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import {
  CONVERSATION_STATES,
  LANGUAGE_LABELS,
  LANGUAGES,
  REASON_LABELS,
} from "@/lib/constants";
import { formatINR, formatISTDateTime } from "@/lib/formatters";

const PAGE_SIZE = 25;

export function ConversationsPage() {
  const { session } = useAuth();
  const token = session?.token ?? "";
  const [searchParams, setSearchParams] = useSearchParams();

  const awbParam = searchParams.get("awb") ?? "";
  const stateParam = searchParams.get("state") ?? "";
  const languageParam = searchParams.get("language") ?? "";
  const takeoverParam = searchParams.get("human_takeover") ?? "";
  const brandParam = searchParams.get("brand") ?? "";
  const pageParam = Math.max(1, Number(searchParams.get("page") || "1") || 1);

  const [awbInput, setAwbInput] = useState(awbParam);
  const [brandInput, setBrandInput] = useState(brandParam);

  const updateParam = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value.trim()) next.set(key, value.trim());
    else next.delete(key);
    if (key !== "page") next.set("page", "1");
    setSearchParams(next);
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const next = new URLSearchParams(searchParams);
    if (awbInput.trim()) next.set("awb", awbInput.trim());
    else next.delete("awb");
    if (brandInput.trim()) next.set("brand", brandInput.trim());
    else next.delete("brand");
    next.set("page", "1");
    setSearchParams(next);
  };

  const clearFilters = () => {
    setAwbInput("");
    setBrandInput("");
    setSearchParams(new URLSearchParams());
  };

  const humanTakeoverFilter =
    takeoverParam === "true" ? true : takeoverParam === "false" ? false : undefined;

  const convsQuery = useQuery({
    queryKey: [
      "ops-conversations",
      awbParam,
      stateParam,
      languageParam,
      takeoverParam,
      brandParam,
      pageParam,
    ],
    queryFn: () =>
      opsApi.listConversations(token, {
        awb: awbParam || undefined,
        state: stateParam || undefined,
        language: languageParam || undefined,
        human_takeover: humanTakeoverFilter,
        brand: brandParam || undefined,
        page: pageParam,
        page_size: PAGE_SIZE,
      }),
    enabled: Boolean(token),
  });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">Customer Conversations</h1>
        <p className="text-xs text-slate-500">
          Inspect multilingual threads, review TMS verification states, and take over cases
          requiring human intervention.
        </p>
      </div>

      <Card>
        <CardContent className="p-4">
          <form onSubmit={handleSubmit} className="grid gap-3 md:grid-cols-3 lg:grid-cols-6">
            <div>
              <label htmlFor="conv-awb" className="mb-1 block text-xs font-medium text-slate-600">
                AWB Search
              </label>
              <Input
                id="conv-awb"
                placeholder="Search AWB..."
                value={awbInput}
                onChange={(e) => setAwbInput(e.target.value)}
              />
            </div>

            <div>
              <label htmlFor="conv-state" className="mb-1 block text-xs font-medium text-slate-600">
                Workflow State
              </label>
              <Select
                id="conv-state"
                value={stateParam}
                onChange={(e) => updateParam("state", e.target.value)}
              >
                <option value="">All States</option>
                {CONVERSATION_STATES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </Select>
            </div>

            <div>
              <label
                htmlFor="conv-language"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Language
              </label>
              <Select
                id="conv-language"
                value={languageParam}
                onChange={(e) => updateParam("language", e.target.value)}
              >
                <option value="">All Languages</option>
                {LANGUAGES.map((l) => (
                  <option key={l} value={l}>
                    {LANGUAGE_LABELS[l] ?? l}
                  </option>
                ))}
              </Select>
            </div>

            <div>
              <label
                htmlFor="conv-takeover"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Human Takeover
              </label>
              <Select
                id="conv-takeover"
                value={takeoverParam}
                onChange={(e) => updateParam("human_takeover", e.target.value)}
              >
                <option value="">All</option>
                <option value="true">Active Takeover</option>
                <option value="false">Automated</option>
              </Select>
            </div>

            <div>
              <label htmlFor="conv-brand" className="mb-1 block text-xs font-medium text-slate-600">
                Brand
              </label>
              <Input
                id="conv-brand"
                placeholder="e.g. Bewakoof"
                value={brandInput}
                onChange={(e) => setBrandInput(e.target.value)}
              />
            </div>

            <div className="flex items-end gap-2">
              <Button type="submit" className="flex-1">
                <Search className="h-3.5 w-3.5" />
                Apply
              </Button>
              <Button type="button" variant="outline" onClick={clearFilters} title="Clear filters">
                <X className="h-3.5 w-3.5" />
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      {convsQuery.isLoading ? (
        <LoadingState label="Loading conversations..." />
      ) : convsQuery.isError ? (
        <ErrorState error={convsQuery.error} onRetry={() => convsQuery.refetch()} />
      ) : !convsQuery.data || convsQuery.data.items.length === 0 ? (
        <EmptyState
          title="No conversations found"
          description="Adjust your filters or wait for outbound NDR conversations to be initiated."
        />
      ) : (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th className="px-3 py-2.5 font-medium">Conversation</th>
                  <th className="px-3 py-2.5 font-medium">AWB / Brand</th>
                  <th className="px-3 py-2.5 font-medium">NDR Reason</th>
                  <th className="px-3 py-2.5 font-medium">Language</th>
                  <th className="px-3 py-2.5 font-medium">State</th>
                  <th className="px-3 py-2.5 font-medium">Control</th>
                  <th className="px-3 py-2.5 font-medium">Cost</th>
                  <th className="px-3 py-2.5 font-medium">Last Activity</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white">
                {convsQuery.data.items.map((c) => {
                  const needsAction =
                    c.state === "HUMAN_REVIEW" || c.state === "ACTION_FAILED" || c.human_takeover;
                  return (
                    <tr key={c.id} className={needsAction ? "bg-amber-50/30 hover:bg-amber-50/60" : "hover:bg-slate-50"}>
                      <td className="px-3 py-2.5 font-mono">
                        <Link
                          to={`/conversations/${c.id}`}
                          className="font-medium text-blue-600 hover:underline"
                        >
                          {c.id.slice(0, 8)}...
                        </Link>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="font-mono font-medium text-slate-900">{c.awb}</div>
                        <div className="text-[11px] text-slate-500">{c.brand ?? "—"}</div>
                      </td>
                      <td className="px-3 py-2.5 text-slate-700">
                        {c.reason_code ? (REASON_LABELS[c.reason_code] ?? c.reason_code) : "—"}
                      </td>
                      <td className="px-3 py-2.5 text-slate-700">
                        {c.detected_language
                          ? (LANGUAGE_LABELS[c.detected_language] ?? c.detected_language)
                          : "—"}
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex flex-wrap items-center gap-1">
                          <ConversationStateBadge state={c.state} />
                          {c.state === "ACTION_FAILED" ? (
                            <Badge tone="danger">Action Required</Badge>
                          ) : null}
                        </div>
                      </td>
                      <td className="px-3 py-2.5">
                        {c.human_takeover ? (
                          <Badge tone="warning">
                            <UserCheck className="h-3 w-3" />
                            {c.assigned_operator ? `Ops: ${c.assigned_operator}` : "Takeover Active"}
                          </Badge>
                        ) : (
                          <Badge tone="neutral">Automated</Badge>
                        )}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-slate-700">
                        {formatINR(c.cost_inr)}
                        <span className="ml-1 text-[10px] text-slate-400">({c.cost_source})</span>
                      </td>
                      <td className="px-3 py-2.5 text-slate-600">
                        {formatISTDateTime(c.updated_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <PaginationControls
            page={convsQuery.data.page}
            pageSize={convsQuery.data.page_size}
            total={convsQuery.data.total}
            hasNext={convsQuery.data.has_next}
            onPageChange={(next) => updateParam("page", String(next))}
          />
        </Card>
      )}
    </div>
  );
}
