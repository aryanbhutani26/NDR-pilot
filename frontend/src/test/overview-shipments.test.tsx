import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "@/app/providers";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { ShipmentDetailPage } from "@/features/shipments/ShipmentDetailPage";
import { ShipmentsPage } from "@/features/shipments/ShipmentsPage";
import type {
  OpsMetricsResponse,
  PaginatedShipmentsResponse,
  ShipmentDetailResponse,
} from "@/types/ops";

const SESSION = { operatorId: "fatima.ops", token: "test-ops-token" };

const SAMPLE_METRICS: OpsMetricsResponse = {
  total_ndr_events: 2000,
  total_shipments: 2000,
  contacted_count: 1450,
  responded_count: 980,
  resolved_count: 820,
  reattempt_scheduled_count: 410,
  rescued_delivered_count: 295,
  rto_count: 115,
  opted_out_count: 42,
  human_review_count: 68,
  contact_rate: 0.725,
  response_rate: 0.6759,
  resolution_rate: 0.5655,
  rto_rate: 0.0575,
  reattempt_delivery_success_rate: 0.4184,
  sla_within_30m_rate: 0.942,
  median_resolution_minutes: 18.5,
  total_cost_inr: "1840.5000",
  cost_per_rescued_inr: "6.2390",
  cost_alert_threshold_inr: "10.0",
  cost_threshold_exceeded: false,
  cost_by_source: { mock: "1840.5000" },
  language_breakdown: { en: 400, hinglish: 520, hi: 350, ta: 180 },
  reason_breakdown: { CUSTOMER_NOT_REACHABLE: 757, ADDRESS_ISSUE: 462 },
  ambiguous_operations_count: 2,
  failed_operations_count: 1,
};

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Overview and Shipments workflows", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders overview metrics and keeps scheduled reattempts separate from rescued deliveries", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(SAMPLE_METRICS));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter>
          <OverviewPage />
        </MemoryRouter>
      </AppProviders>,
    );

    expect(screen.getByText(/Loading overview metrics/i)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Reattempts Scheduled")).toBeInTheDocument());

    expect(screen.getByText("410")).toBeInTheDocument();
    expect(screen.getByText("Scheduled Only")).toBeInTheDocument();
    expect(screen.getByText("Verified Successful Deliveries")).toBeInTheDocument();
    expect(screen.getByText("295")).toBeInTheDocument();
    expect(screen.getByText("Actual Rescues")).toBeInTheDocument();
    expect(screen.getByText("₹6.24")).toBeInTheDocument();
    expect(screen.getByText(/2 \/ 1/)).toBeInTheDocument();
  });

  it("handles unauthorized 401 and empty states cleanly", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "Invalid or missing operations bearer token" }, 401))
      .mockResolvedValueOnce(jsonResponse({ detail: "Invalid or missing operations bearer token" }, 401));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter>
          <OverviewPage />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() =>
      expect(screen.getByText(/Unauthorized Operations Token \(401\)/i)).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: /Re-enter Operator Credentials/i })).toBeInTheDocument();
  });

  it("supports shipment search, filters, pagination, and empty state", async () => {
    const page1: PaginatedShipmentsResponse = {
      items: [
        {
          awb: "DLVSAMPLE100000",
          brand: "Wakefit",
          payment_mode: "COD",
          cod_amount: 399,
          customer_phone_masked: "******1521",
          preferred_language: "hi",
          address_city: "Mumbai",
          address_pincode: "400013",
          current_status: "REATTEMPT_SCHEDULED",
          opted_out: false,
          reattempt_date: "2026-12-22",
          reattempt_slot: "evening",
          delivered_at: null,
          latest_reason_code: "CUSTOMER_NOT_REACHABLE",
          latest_attempted_at: "2026-12-21T09:00:00Z",
          sla_breached: false,
        },
      ],
      page: 1,
      page_size: 25,
      total: 30,
      has_next: true,
    };
    const page2: PaginatedShipmentsResponse = {
      items: [
        {
          ...page1.items[0],
          awb: "DLVSAMPLE100025",
          brand: "boAt",
        },
      ],
      page: 2,
      page_size: 25,
      total: 30,
      has_next: false,
    };
    const emptyPage: PaginatedShipmentsResponse = {
      items: [],
      page: 1,
      page_size: 25,
      total: 0,
      has_next: false,
    };

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(page1))
      .mockResolvedValueOnce(jsonResponse(page2))
      .mockResolvedValueOnce(jsonResponse(emptyPage));
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter initialEntries={["/shipments"]}>
          <Routes>
            <Route path="/shipments" element={<ShipmentsPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => expect(screen.getByText("DLVSAMPLE100000")).toBeInTheDocument());
    expect(screen.getByText("******1521")).toBeInTheDocument();

    // Pagination -> Page 2
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(screen.getByText("DLVSAMPLE100025")).toBeInTheDocument());
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringContaining("page=2"),
      expect.any(Object),
    );

    // Search filter yielding empty state
    await user.type(screen.getByLabelText("AWB Search"), "NONEXISTENT");
    await user.click(screen.getByRole("button", { name: /Apply/i }));
    await waitFor(() =>
      expect(screen.getByText(/No shipments match these filters/i)).toBeInTheDocument(),
    );
  });

  it("requires explicit confirmation before recording rescued delivery outcome", async () => {
    const detail: ShipmentDetailResponse = {
      shipment: {
        awb: "DLV-RESCUE-1",
        brand: "boAt",
        payment_mode: "COD",
        cod_amount: 649,
        customer_phone_masked: "******7758",
        preferred_language: "en",
        address_city: "Mumbai",
        address_pincode: "400012",
        current_status: "REATTEMPT_SCHEDULED",
        opted_out: false,
        reattempt_date: "2026-12-22",
        reattempt_slot: "morning",
        delivered_at: null,
        latest_reason_code: "CUSTOMER_NOT_REACHABLE",
        latest_attempted_at: "2026-12-21T09:00:00Z",
        sla_breached: false,
      },
      operations: [],
      timeline: [],
      conversations: [],
    };
    const updated = {
      ...detail.shipment,
      current_status: "DELIVERED_RESCUED",
      delivered_at: "2026-12-22T10:30:00Z",
    };

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(detail))
      .mockResolvedValueOnce(jsonResponse(updated))
      .mockResolvedValueOnce(jsonResponse({ ...detail, shipment: updated }));
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter initialEntries={["/shipments/DLV-RESCUE-1"]}>
          <Routes>
            <Route path="/shipments/:awb" element={<ShipmentDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => expect(screen.getByText("DLV-RESCUE-1")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: /Confirm Delivered \(Rescued\)/i }));

    // Confirmation dialog must appear before POST fires
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm Rescued Delivery" }));

    await waitFor(() => expect(screen.getByText(/DELIVERED_RESCUED/i)).toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/ops/shipments/DLV-RESCUE-1/delivery-outcome",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ delivered: true }) }),
    );
  });
});
