import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "@/app/providers";
import { AppRoutes } from "@/app/router";
import { AnalyticsPage } from "@/features/analytics/AnalyticsPage";
import { OverviewPage } from "@/features/overview/OverviewPage";

const SESSION = { operatorId: "fatima.ops", token: "test-ops-token" };

const SAMPLE_METRICS = {
  total_ndr_events: 100,
  total_shipments: 100,
  contacted_count: 80,
  responded_count: 60,
  resolved_count: 50,
  reattempt_scheduled_count: 25,
  rescued_delivered_count: 10,
  rto_count: 15,
  opted_out_count: 3,
  human_review_count: 5,
  contact_rate: 0.8,
  response_rate: 0.75,
  resolution_rate: 0.625,
  rto_rate: 0.15,
  reattempt_delivery_success_rate: 0.2857,
  sla_within_30m_rate: 0.9,
  median_resolution_minutes: 22.0,
  total_cost_inr: "125.0000",
  cost_per_rescued_inr: "12.5000",
  cost_alert_threshold_inr: "10.0",
  cost_threshold_exceeded: true,
  cost_by_source: { mock: "125.0000" },
  language_breakdown: { en: 40, hi: 20 },
  reason_breakdown: { CUSTOMER_NOT_REACHABLE: 60 },
  ambiguous_operations_count: 0,
  failed_operations_count: 0,
};

describe("Analytics, in-memory auth, and timeout/error states", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps operator token in memory only and authenticates console routes", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            database: "connected",
            redis: "connected",
            tms_mode: "mock",
            llm_mode: "mock",
            eval_api_enabled: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify(SAMPLE_METRICS), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppProviders>,
    );

    expect(await screen.findByText(/Start Operator Session/i)).toBeInTheDocument();

    await user.type(screen.getByLabelText("Operator ID"), "fatima.ops");
    await user.type(screen.getByLabelText("Operations Bearer Token"), "secret-pilot-token");
    await user.click(screen.getByRole("button", { name: /Start Operator Session/i }));

    await waitFor(() => expect(screen.getByText("Operations Overview")).toBeInTheDocument());
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("restores authenticated operator session across page refresh via HttpOnly session endpoint", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/ops/auth/session")) {
        return new Response(
          JSON.stringify({ authenticated: true, operator_id: "aryan.ops" }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/health")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            database: "connected",
            redis: "connected",
            tms_mode: "mock",
            llm_mode: "mock",
            eval_api_enabled: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify(SAMPLE_METRICS), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => expect(screen.getByText("Operations Overview")).toBeInTheDocument());
    expect(screen.getByText("aryan.ops")).toBeInTheDocument();
  });

  it("renders analytics with separate rescued vs scheduled counts and cost alert", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(SAMPLE_METRICS), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter>
          <AnalyticsPage />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => expect(screen.getByText("Pilot Analytics")).toBeInTheDocument());
    expect(screen.getByText("Unit Economics Alert")).toBeInTheDocument();
    expect(screen.getByText("₹12.50")).toBeInTheDocument();
    expect(screen.getByText(/10 rescued · 25 scheduled/i)).toBeInTheDocument();
  });

  it("surfaces network timeout errors cleanly", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new DOMException("Aborted", "AbortError"));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter>
          <OverviewPage />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => expect(screen.getByText("Request Timed Out")).toBeInTheDocument(), {
      timeout: 3000,
    });
  });
});
