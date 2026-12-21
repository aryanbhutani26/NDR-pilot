import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppProviders } from "@/app/providers";
import { ConversationDetailPage } from "@/features/conversations/ConversationDetailPage";
import { WorkersHealthPage } from "@/features/workers/WorkersHealthPage";
import type { ConversationDetailResponse, WorkerStatusResponse } from "@/types/ops";

const SESSION = { operatorId: "fatima.ops", token: "test-ops-token" };
const CONV_ID = "11111111-1111-1111-1111-111111111111";

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeDetail(humanTakeover: boolean): ConversationDetailResponse {
  return {
    conversation: {
      id: CONV_ID,
      awb: "DLVTEST1001",
      brand: "Bewakoof",
      reason_code: "CUSTOMER_NOT_REACHABLE",
      state: humanTakeover ? "HUMAN_REVIEW" : "CONTACTED",
      detected_language: "hinglish",
      active_intent: "reattempt",
      reminder_count: 0,
      human_takeover: humanTakeover,
      assigned_operator: humanTakeover ? "fatima.ops" : null,
      cost_inr: "0.3000",
      cost_source: "mock",
      updated_at: "2026-12-21T09:10:00Z",
    },
    shipment: {
      awb: "DLVTEST1001",
      brand: "Bewakoof",
      payment_mode: "COD",
      cod_amount: 599,
      customer_phone_masked: "******3210",
      preferred_language: "hinglish",
      address_city: "Mumbai",
      address_pincode: "400021",
      current_status: "CONTACTED",
      opted_out: false,
      reattempt_date: null,
      reattempt_slot: null,
      delivered_at: null,
      latest_reason_code: "CUSTOMER_NOT_REACHABLE",
      latest_attempted_at: "2026-12-21T09:00:00Z",
      sla_breached: false,
    },
    // Intentionally out-of-order timestamps to verify chronological sorting in UI
    messages: [
      {
        id: "m2",
        sender: "customer",
        content: "Second: Kal shaam ko bhej do",
        language: "hinglish",
        created_at: "2026-12-21T09:05:00Z",
      },
      {
        id: "m1",
        sender: "agent",
        content: "First: Namaste, slot batayein",
        language: "hinglish",
        created_at: "2026-12-21T09:01:00Z",
      },
    ],
    operations: [
      {
        id: "op1",
        idempotency_key: "SCHEDULE_REATTEMPT:DLVTEST1001:NDR1",
        awb: "DLVTEST1001",
        operation_type: "SCHEDULE_REATTEMPT",
        status: "AMBIGUOUS",
        attempt_count: 1,
        tms_operation_ref: null,
        last_error: "Write response lost",
        verified_at: null,
        created_at: "2026-12-21T09:06:00Z",
      },
    ],
    timeline: [
      {
        id: "t1",
        awb: "DLVTEST1001",
        conversation_id: CONV_ID,
        event_type: "TMS_OP_AMBIGUOUS",
        actor: "system",
        operation_ref: null,
        summary: "Write response lost; reconciling",
        metadata: {},
        created_at: "2026-12-21T09:06:00Z",
      },
    ],
  };
}

describe("Conversation management, takeover, reply validation, and TMS ambiguity", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("orders messages chronologically, flags AMBIGUOUS TMS ops as unverified, and handles takeover/reply/release", async () => {
    const initial = makeDetail(false);
    const takenOver = makeDetail(true);
    const withReply: ConversationDetailResponse = {
      ...takenOver,
      messages: [
        ...takenOver.messages,
        {
          id: "m3",
          sender: "operator",
          content: "Manual operator update: scheduled check in progress.",
          language: "hinglish",
          created_at: "2026-12-21T09:07:00Z",
        },
      ],
    };
    const released = makeDetail(false);

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith(`/api/ops/conversations/${CONV_ID}`) && (!init?.method || init.method === "GET")) {
        // Return progressive state based on call count
        const getCalls = fetchMock.mock.calls.filter(
          (c) => String(c[0]).endsWith(`/api/ops/conversations/${CONV_ID}`),
        ).length;
        if (getCalls === 1) return jsonResponse(initial);
        if (getCalls === 2) return jsonResponse(takenOver);
        if (getCalls === 3) return jsonResponse(withReply);
        return jsonResponse(released);
      }
      if (url.endsWith("/takeover")) return jsonResponse(takenOver.conversation);
      if (url.endsWith("/reply")) {
        return jsonResponse(withReply.messages[2]);
      }
      if (url.endsWith("/release")) return jsonResponse(released.conversation);
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter initialEntries={[`/conversations/${CONV_ID}`]}>
          <Routes>
            <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() =>
      expect(screen.getByText("First: Namaste, slot batayein")).toBeInTheDocument(),
    );

    // 1. Chronological message ordering check
    const renderedMsgs = screen.getAllByText(/^(First:|Second:)/);
    expect(renderedMsgs[0]).toHaveTextContent("First: Namaste, slot batayein");
    expect(renderedMsgs[1]).toHaveTextContent("Second: Kal shaam ko bhej do");

    // 2. Ambiguous TMS operation MUST be labeled unverified and NEVER verified
    expect(screen.getByText("Ambiguous (Unverified)")).toBeInTheDocument();
    expect(screen.getByText(/Ambiguous TMS Operation Detected/i)).toBeInTheDocument();
    expect(screen.queryByText(/^Verified$/)).not.toBeInTheDocument();

    // 3. Takeover pauses automation and enables reply composer
    await user.click(screen.getByRole("button", { name: /Take Over Conversation/i }));
    await waitFor(() =>
      expect(
        screen.getByText(/Human Takeover Active — Automated Messaging Paused/i),
      ).toBeInTheDocument(),
    );

    // 4. Empty reply validation prevents submission
    await user.click(screen.getByRole("button", { name: /Send Operator Reply/i }));
    await waitFor(() =>
      expect(screen.getByText(/Please enter a reply message before sending/i)).toBeInTheDocument(),
    );

    // 5. Valid reply submission refreshes thread
    const textarea = screen.getByPlaceholderText(/Write a clear, policy-compliant reply/i);
    await user.type(textarea, "Manual operator update: scheduled check in progress.");
    await user.click(screen.getByRole("button", { name: /Send Operator Reply/i }));
    await waitFor(() =>
      expect(
        screen.getByText("Manual operator update: scheduled check in progress."),
      ).toBeInTheDocument(),
    );

    // 6. Release requires confirmation dialog
    await user.click(screen.getByRole("button", { name: /Release to Automation/i }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm Release" }));
    await waitFor(() => expect(screen.getByText("Automation Active")).toBeInTheDocument());
  });

  it("displays API error cleanly when operator reply fails", async () => {
    const takenOver = makeDetail(true);
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/reply")) {
        return jsonResponse({ detail: "Backend write failed" }, 500);
      }
      return jsonResponse(takenOver);
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter initialEntries={[`/conversations/${CONV_ID}`]}>
          <Routes>
            <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() =>
      expect(screen.getByPlaceholderText(/Write a clear, policy-compliant reply/i)).toBeInTheDocument(),
    );
    await user.type(
      screen.getByPlaceholderText(/Write a clear, policy-compliant reply/i),
      "Checking with hub now",
    );
    await user.click(screen.getByRole("button", { name: /Send Operator Reply/i }));

    await waitFor(() => expect(screen.getByText(/Failed to Send Reply/i)).toBeInTheDocument());
    expect(screen.getByText(/Backend write failed/i)).toBeInTheDocument();
  });

  it("renders workers & health accurately without synthesizing lease expiry", async () => {
    const workerStatus: WorkerStatusResponse = {
      poller_status: "IDLE",
      last_completed_page: 0,
      last_ndr_id: "NDRSAMPLE02000",
      total_events_ingested: 2000,
      last_run_completed_at: "2026-12-21T08:30:00Z",
      last_error: null,
      ambiguous_operations_count: 1,
      failed_operations_count: 0,
      eligible_reminders_count: 4,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return jsonResponse({
          status: "ok",
          database: "connected",
          redis: "connected",
          tms_mode: "mock",
          llm_mode: "mock",
          eval_api_enabled: false,
        });
      }
      if (url.endsWith("/api/ops/workers/status")) {
        return jsonResponse(workerStatus);
      }
      return jsonResponse([]);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AppProviders initialSession={SESSION}>
        <MemoryRouter>
          <WorkersHealthPage />
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => expect(screen.getByText("NDRSAMPLE02000")).toBeInTheDocument());
    expect(screen.getByText("IDLE")).toBeInTheDocument();
    expect(screen.getByText("2000")).toBeInTheDocument();
    expect(screen.getByText(/1 ambiguous · 0 failed/i)).toBeInTheDocument();
  });
});
