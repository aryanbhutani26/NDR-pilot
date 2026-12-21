import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Search, X } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  PaginationControls,
} from "@/components/shared/QueryStates";
import { ShipmentStatusBadge } from "@/components/shared/StatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import {
  LANGUAGE_LABELS,
  LANGUAGES,
  NDR_REASON_CODES,
  REASON_LABELS,
  SHIPMENT_STATUSES,
} from "@/lib/constants";
import { formatINR, formatISTDateTime } from "@/lib/formatters";

const PAGE_SIZE = 25;

export function ShipmentsPage() {
  const { session } = useAuth();
  const token = session?.token ?? "";
  const [searchParams, setSearchParams] = useSearchParams();

  const awbParam = searchParams.get("awb") ?? "";
  const statusParam = searchParams.get("status") ?? "";
  const reasonParam = searchParams.get("reason_code") ?? "";
  const languageParam = searchParams.get("language") ?? "";
  const brandParam = searchParams.get("brand") ?? "";
  const dateFromParam = searchParams.get("date_from") ?? "";
  const dateToParam = searchParams.get("date_to") ?? "";
  const pageParam = Math.max(1, Number(searchParams.get("page") || "1") || 1);

  const [awbInput, setAwbInput] = useState(awbParam);
  const [brandInput, setBrandInput] = useState(brandParam);

  const updateParam = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value.trim()) {
      next.set(key, value.trim());
    } else {
      next.delete(key);
    }
    if (key !== "page") {
      next.set("page", "1");
    }
    setSearchParams(next);
  };

  const handleSearchSubmit = (e: FormEvent) => {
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

  const shipmentsQuery = useQuery({
    queryKey: [
      "ops-shipments",
      awbParam,
      statusParam,
      reasonParam,
      languageParam,
      brandParam,
      dateFromParam,
      dateToParam,
      pageParam,
    ],
    queryFn: () =>
      opsApi.listShipments(token, {
        awb: awbParam || undefined,
        status: statusParam || undefined,
        reason_code: reasonParam || undefined,
        language: languageParam || undefined,
        brand: brandParam || undefined,
        date_from: dateFromParam || undefined,
        date_to: dateToParam || undefined,
        page: pageParam,
        page_size: PAGE_SIZE,
      }),
    enabled: Boolean(token),
  });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">NDR Shipments</h1>
        <p className="text-xs text-slate-500">
          Search by AWB or filter by NDR reason, operational status, brand, language, and attempt
          date. Customer phone numbers remain masked.
        </p>
      </div>

      {/* Filters */}
      <Card>
        <CardContent className="p-4">
          <form onSubmit={handleSearchSubmit} className="grid gap-3 md:grid-cols-4 lg:grid-cols-6">
            <div>
              <label htmlFor="filter-awb" className="mb-1 block text-xs font-medium text-slate-600">
                AWB Search
              </label>
              <Input
                id="filter-awb"
                placeholder="e.g. DLVSAMPLE100000"
                value={awbInput}
                onChange={(e) => setAwbInput(e.target.value)}
              />
            </div>

            <div>
              <label
                htmlFor="filter-status"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Shipment Status
              </label>
              <Select
                id="filter-status"
                value={statusParam}
                onChange={(e) => updateParam("status", e.target.value)}
              >
                <option value="">All Statuses</option>
                {SHIPMENT_STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </Select>
            </div>

            <div>
              <label
                htmlFor="filter-reason"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                NDR Reason
              </label>
              <Select
                id="filter-reason"
                value={reasonParam}
                onChange={(e) => updateParam("reason_code", e.target.value)}
              >
                <option value="">All Reasons</option>
                {NDR_REASON_CODES.map((r) => (
                  <option key={r} value={r}>
                    {REASON_LABELS[r] ?? r}
                  </option>
                ))}
              </Select>
            </div>

            <div>
              <label
                htmlFor="filter-language"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Preferred Language
              </label>
              <Select
                id="filter-language"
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
                htmlFor="filter-brand"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Brand
              </label>
              <Input
                id="filter-brand"
                placeholder="e.g. boAt"
                value={brandInput}
                onChange={(e) => setBrandInput(e.target.value)}
              />
            </div>

            <div className="flex items-end gap-2">
              <Button type="submit" className="flex-1">
                <Search className="h-3.5 w-3.5" />
                Apply
              </Button>
              <Button type="button" variant="outline" onClick={clearFilters} title="Reset filters">
                <X className="h-3.5 w-3.5" />
              </Button>
            </div>

            <div>
              <label
                htmlFor="filter-date-from"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Attempt From
              </label>
              <Input
                id="filter-date-from"
                type="date"
                value={dateFromParam}
                onChange={(e) => updateParam("date_from", e.target.value)}
              />
            </div>

            <div>
              <label
                htmlFor="filter-date-to"
                className="mb-1 block text-xs font-medium text-slate-600"
              >
                Attempt To
              </label>
              <Input
                id="filter-date-to"
                type="date"
                value={dateToParam}
                onChange={(e) => updateParam("date_to", e.target.value)}
              />
            </div>
          </form>
        </CardContent>
      </Card>

      {/* Table */}
      {shipmentsQuery.isLoading ? (
        <LoadingState label="Loading shipments..." />
      ) : shipmentsQuery.isError ? (
        <ErrorState error={shipmentsQuery.error} onRetry={() => shipmentsQuery.refetch()} />
      ) : !shipmentsQuery.data || shipmentsQuery.data.items.length === 0 ? (
        <EmptyState
          title="No shipments match these filters"
          description="Try clearing filters or ingesting NDR events via the polling worker."
        />
      ) : (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th className="px-3 py-2.5 font-medium">AWB</th>
                  <th className="px-3 py-2.5 font-medium">Brand</th>
                  <th className="px-3 py-2.5 font-medium">Status</th>
                  <th className="px-3 py-2.5 font-medium">NDR Reason</th>
                  <th className="px-3 py-2.5 font-medium">City / Pin</th>
                  <th className="px-3 py-2.5 font-medium">COD</th>
                  <th className="px-3 py-2.5 font-medium">Phone</th>
                  <th className="px-3 py-2.5 font-medium">SLA</th>
                  <th className="px-3 py-2.5 font-medium">Attempted At</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white">
                {shipmentsQuery.data.items.map((ship) => (
                  <tr key={ship.awb} className="hover:bg-slate-50">
                    <td className="px-3 py-2.5 font-mono font-medium">
                      <Link
                        to={`/shipments/${encodeURIComponent(ship.awb)}`}
                        className="text-blue-600 hover:underline"
                      >
                        {ship.awb}
                      </Link>
                    </td>
                    <td className="px-3 py-2.5 text-slate-800">{ship.brand}</td>
                    <td className="px-3 py-2.5">
                      <ShipmentStatusBadge status={ship.current_status} />
                    </td>
                    <td className="px-3 py-2.5 text-slate-700">
                      {ship.latest_reason_code
                        ? (REASON_LABELS[ship.latest_reason_code] ?? ship.latest_reason_code)
                        : "—"}
                    </td>
                    <td className="px-3 py-2.5 text-slate-700">
                      {ship.address_city} ({ship.address_pincode})
                    </td>
                    <td className="px-3 py-2.5 font-medium text-slate-800">
                      {formatINR(ship.cod_amount)}
                    </td>
                    <td className="px-3 py-2.5 font-mono text-slate-500">
                      {ship.customer_phone_masked}
                    </td>
                    <td className="px-3 py-2.5">
                      {ship.sla_breached === null ? (
                        <Badge tone="neutral">Uncontacted</Badge>
                      ) : ship.sla_breached ? (
                        <Badge tone="danger">Breached</Badge>
                      ) : (
                        <Badge tone="success">Within 30m</Badge>
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-slate-600">
                      {formatISTDateTime(ship.latest_attempted_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <PaginationControls
            page={shipmentsQuery.data.page}
            pageSize={shipmentsQuery.data.page_size}
            total={shipmentsQuery.data.total}
            hasNext={shipmentsQuery.data.has_next}
            onPageChange={(next) => updateParam("page", String(next))}
          />
        </Card>
      )}
    </div>
  );
}
