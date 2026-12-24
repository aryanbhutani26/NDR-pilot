export type ShipmentStatus =
  | "NDR_OPEN"
  | "CONTACTED"
  | "REATTEMPT_SCHEDULED"
  | "ADDRESS_UPDATED"
  | "PREPAID_LINK_SENT"
  | "DELIVERED_RESCUED"
  | "RTO_CONFIRMED"
  | "OPTED_OUT"
  | "HUMAN_REVIEW";

export type ConversationState =
  | "INIT"
  | "CONTACTED"
  | "INTENT_DETECTED"
  | "COLLECTING_INFO"
  | "VALIDATING"
  | "AWAITING_CONFIRMATION"
  | "EXECUTING"
  | "RESOLVED"
  | "HUMAN_REVIEW"
  | "CLOSED"
  | "OPTED_OUT"
  | "ACTION_FAILED";

export type TmsOperationStatus =
  | "PENDING"
  | "IN_FLIGHT"
  | "VERIFIED"
  | "AMBIGUOUS"
  | "FAILED";

export type TmsOperationType =
  | "SCHEDULE_REATTEMPT"
  | "UPDATE_ADDRESS"
  | "CREATE_PAYMENT_LINK"
  | "MARK_RTO"
  | "OPT_OUT";

export type NdrReasonCode =
  | "CUSTOMER_NOT_REACHABLE"
  | "ADDRESS_ISSUE"
  | "FUTURE_DELIVERY_REQUESTED"
  | "CUSTOMER_REFUSED"
  | "COD_NOT_READY";

export type MessageSender = "customer" | "agent" | "operator" | "system";

export type TimelineActor = "system" | "agent" | "customer" | "operator" | "tms" | "worker";

export interface HealthResponse {
  status: string;
  database: string;
  redis: string;
  tms_mode: string;
  llm_mode: string;
  eval_api_enabled: boolean;
}

export interface ShipmentSummaryDTO {
  awb: string;
  brand: string;
  payment_mode: string;
  cod_amount: number;
  customer_phone_masked: string;
  preferred_language: string | null;
  address_city: string;
  address_pincode: string;
  current_status: ShipmentStatus;
  opted_out: boolean;
  reattempt_date: string | null;
  reattempt_slot: string | null;
  delivered_at: string | null;
  latest_reason_code: NdrReasonCode | null;
  latest_attempted_at: string | null;
  sla_breached: boolean | null;
}

export interface PaginatedShipmentsResponse {
  items: ShipmentSummaryDTO[];
  page: number;
  page_size: number;
  total: number;
  has_next: boolean;
}

export interface TimelineEventDTO {
  id: string;
  awb: string;
  conversation_id: string | null;
  event_type: string;
  actor: TimelineActor;
  operation_ref: string | null;
  summary: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface TmsOperationDTO {
  id: string;
  idempotency_key: string;
  awb: string;
  operation_type: TmsOperationType;
  status: TmsOperationStatus;
  attempt_count: number;
  tms_operation_ref: string | null;
  last_error: string | null;
  verified_at: string | null;
  created_at: string;
}

export interface MessageDTO {
  id: string;
  sender: MessageSender;
  content: string;
  language: string | null;
  created_at: string;
}

export interface ConversationSummaryDTO {
  id: string;
  awb: string;
  brand: string | null;
  reason_code: NdrReasonCode | null;
  state: ConversationState;
  detected_language: string | null;
  active_intent: string | null;
  reminder_count: number;
  human_takeover: boolean;
  assigned_operator: string | null;
  cost_inr: string | number;
  cost_source: string;
  updated_at: string;
}

export interface PaginatedConversationsResponse {
  items: ConversationSummaryDTO[];
  page: number;
  page_size: number;
  total: number;
  has_next: boolean;
}

export interface ConversationDetailResponse {
  conversation: ConversationSummaryDTO;
  shipment: ShipmentSummaryDTO;
  messages: MessageDTO[];
  operations: TmsOperationDTO[];
  timeline: TimelineEventDTO[];
}

export interface ShipmentDetailResponse {
  shipment: ShipmentSummaryDTO;
  operations: TmsOperationDTO[];
  timeline: TimelineEventDTO[];
  conversations: ConversationSummaryDTO[];
}

export interface OpsMetricsResponse {
  total_ndr_events: number;
  total_shipments: number;
  contacted_count: number;
  responded_count: number;
  resolved_count: number;
  reattempt_scheduled_count: number;
  rescued_delivered_count: number;
  rto_count: number;
  opted_out_count: number;
  human_review_count: number;
  contact_rate: number;
  response_rate: number;
  resolution_rate: number;
  rto_rate: number;
  reattempt_delivery_success_rate: number;
  sla_within_30m_rate: number;
  median_resolution_minutes: number | null;
  total_cost_inr: string | number;
  llm_cost_inr?: string | number;
  verified_messaging_cost_inr?: string | number;
  simulated_db_only_cost_inr?: string | number;
  cost_per_rescued_inr: string | number | null;
  cost_alert_threshold_inr: string | number;
  cost_threshold_exceeded: boolean;
  cost_by_source: Record<string, string | number>;
  language_breakdown: Record<string, number>;
  reason_breakdown: Record<string, number>;
  ambiguous_operations_count: number;
  failed_operations_count: number;
}

export interface WorkerStatusResponse {
  poller_status: string;
  last_completed_page: number;
  last_ndr_id: string | null;
  total_events_ingested: number;
  last_run_completed_at: string | null;
  last_error: string | null;
  ambiguous_operations_count: number;
  failed_operations_count: number;
  eligible_reminders_count: number;
}

export interface WorkerCycleRunResponse {
  ok: boolean;
  poller: {
    acquired: boolean;
    pages_fetched: number;
    events_created: number;
    completed_full_sweep: boolean;
  };
  outreach: {
    batches_run: number;
    batch_size: number;
    jobs_created: number;
    dispatched_count: number;
    skipped_count: number;
    db_only_count: number;
    provider_accepted_count: number;
    delivered_count: number;
  };
  reminders: {
    evaluated: number;
    reminders_sent: number;
    handed_to_ops: number;
  };
  reconciliation: {
    checked: number;
    verified: number;
    still_ambiguous: number;
  };
}

export interface OpsSessionResponse {
  authenticated: boolean;
  operator_id: string | null;
  role?: "operator" | "reviewer" | null;
}

export interface ReviewerDemoConfigResponse {
  enabled: boolean;
  operator_id: string;
  passcode_configured: boolean;
  restricted_actions: string[];
}
