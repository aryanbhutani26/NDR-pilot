import type {
  ConversationDetailResponse,
  HealthResponse,
  MessageDTO,
  OpsMetricsResponse,
  OpsSessionResponse,
  PaginatedConversationsResponse,
  PaginatedShipmentsResponse,
  ReviewerDemoConfigResponse,
  ShipmentDetailResponse,
  ShipmentSummaryDTO,
  TmsOperationDTO,
  WorkerCycleRunResponse,
  WorkerStatusResponse,
  ConversationSummaryDTO,
} from "@/types/ops";

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");
const REQUEST_TIMEOUT_MS = 15000;

export class ApiError extends Error {
  readonly status: number;
  readonly isTimeout: boolean;
  readonly isUnauthorized: boolean;

  constructor(message: string, status: number, isTimeout = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.isTimeout = isTimeout;
    this.isUnauthorized = status === 401;
  }
}

function buildUrl(path: string, params?: Record<string, string | number | boolean | undefined>): string {
  const url = `${API_BASE_URL}${path}`;
  if (!params) return url;
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `${url}?${qs}` : url;
}

async function requestJson<T>(
  path: string,
  options: {
    method?: "GET" | "POST" | "DELETE";
    token?: string;
    params?: Record<string, string | number | boolean | undefined>;
    body?: unknown;
    timeoutMs?: number;
  } = {},
): Promise<T> {
  const controller = new AbortController();
  const timeoutDuration = options.timeoutMs ?? REQUEST_TIMEOUT_MS;
  const timer = window.setTimeout(() => controller.abort(), timeoutDuration);

  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options.token && options.token !== "__cookie_session__") {
    headers["Authorization"] = `Bearer ${options.token}`;
  }

  try {
    const response = await fetch(buildUrl(path, options.params), {
      method: options.method ?? "GET",
      headers,
      credentials: API_BASE_URL ? "include" : "same-origin",
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });

    if (!response.ok) {
      let detail = `Request failed with status ${response.status}`;
      try {
        const errBody = (await response.json()) as { detail?: string };
        if (errBody.detail) detail = errBody.detail;
      } catch {
        // Ignore non-JSON error bodies
      }
      throw new ApiError(detail, response.status);
    }

    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError("Request timed out after 15 seconds", 0, true);
    }
    throw new ApiError("Network error communicating with backend API", 0, false);
  } finally {
    window.clearTimeout(timer);
  }
}

export interface ShipmentFilters {
  awb?: string;
  reason_code?: string;
  language?: string;
  status?: string;
  brand?: string;
  date_from?: string;
  date_to?: string;
  page?: number;
  page_size?: number;
}

export interface ConversationFilters {
  state?: string;
  language?: string;
  human_takeover?: boolean;
  awb?: string;
  brand?: string;
  page?: number;
  page_size?: number;
}

export const opsApi = {
  getHealth: () => requestJson<HealthResponse>("/health"),

  getMetrics: (token: string) =>
    requestJson<OpsMetricsResponse>("/api/ops/metrics", { token }),

  listShipments: (token: string, filters: ShipmentFilters = {}) =>
    requestJson<PaginatedShipmentsResponse>("/api/ops/shipments", {
      token,
      params: { ...filters },
    }),

  getShipmentDetail: (token: string, awb: string) =>
    requestJson<ShipmentDetailResponse>(`/api/ops/shipments/${encodeURIComponent(awb)}`, {
      token,
    }),

  recordDeliveryOutcome: (token: string, awb: string, delivered: boolean) =>
    requestJson<ShipmentSummaryDTO>(
      `/api/ops/shipments/${encodeURIComponent(awb)}/delivery-outcome`,
      {
        method: "POST",
        token,
        body: { delivered },
      },
    ),

  listConversations: (token: string, filters: ConversationFilters = {}) =>
    requestJson<PaginatedConversationsResponse>("/api/ops/conversations", {
      token,
      params: { ...filters },
    }),

  getConversationDetail: (token: string, conversationId: string) =>
    requestJson<ConversationDetailResponse>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}`,
      { token },
    ),

  takeoverConversation: (token: string, conversationId: string, operatorId: string) =>
    requestJson<ConversationSummaryDTO>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/takeover`,
      {
        method: "POST",
        token,
        body: { operator_id: operatorId },
      },
    ),

  releaseConversation: (token: string, conversationId: string, operatorId: string) =>
    requestJson<ConversationSummaryDTO>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/release`,
      {
        method: "POST",
        token,
        body: { operator_id: operatorId },
      },
    ),

  sendOperatorReply: (
    token: string,
    conversationId: string,
    operatorId: string,
    text: string,
  ) =>
    requestJson<MessageDTO>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/reply`,
      {
        method: "POST",
        token,
        body: { operator_id: operatorId, text },
      },
    ),

  listOperations: (
    token: string,
    filters: { status?: string; awb?: string; operation_type?: string; limit?: number } = {},
  ) =>
    requestJson<TmsOperationDTO[]>("/api/ops/operations", {
      token,
      params: filters,
    }),

  getWorkerStatus: (token: string) =>
    requestJson<WorkerStatusResponse>("/api/ops/workers/status", { token }),

  runWorkerCycle: (token: string) =>
    requestJson<WorkerCycleRunResponse>("/api/ops/workers/run-once", {
      method: "POST",
      token,
      timeoutMs: 45000,
    }),

  createOpsSession: (operatorId: string, token: string) =>
    requestJson<OpsSessionResponse>(
      "/api/ops/auth/session",
      {
        method: "POST",
        body: { operator_id: operatorId, token },
      },
    ),

  getOpsSession: () =>
    requestJson<OpsSessionResponse>(
      "/api/ops/auth/session",
    ),

  deleteOpsSession: () =>
    requestJson<OpsSessionResponse>(
      "/api/ops/auth/session",
      { method: "DELETE" },
    ),

  getReviewerDemoConfig: () =>
    requestJson<ReviewerDemoConfigResponse>(
      "/api/ops/auth/demo",
    ),

  createReviewerDemoSession: () =>
    requestJson<OpsSessionResponse>(
      "/api/ops/auth/demo",
      { method: "POST" },
    ),
};
