import type {
  ConversationState,
  NdrReasonCode,
  ShipmentStatus,
  TmsOperationStatus,
} from "@/types/ops";

export const SHIPMENT_STATUSES: ShipmentStatus[] = [
  "NDR_OPEN",
  "CONTACTED",
  "REATTEMPT_SCHEDULED",
  "ADDRESS_UPDATED",
  "PREPAID_LINK_SENT",
  "DELIVERED_RESCUED",
  "RTO_CONFIRMED",
  "OPTED_OUT",
  "HUMAN_REVIEW",
];

export const CONVERSATION_STATES: ConversationState[] = [
  "INIT",
  "CONTACTED",
  "INTENT_DETECTED",
  "COLLECTING_INFO",
  "VALIDATING",
  "AWAITING_CONFIRMATION",
  "EXECUTING",
  "RESOLVED",
  "HUMAN_REVIEW",
  "CLOSED",
  "OPTED_OUT",
  "ACTION_FAILED",
];

export const NDR_REASON_CODES: NdrReasonCode[] = [
  "CUSTOMER_NOT_REACHABLE",
  "ADDRESS_ISSUE",
  "FUTURE_DELIVERY_REQUESTED",
  "CUSTOMER_REFUSED",
  "COD_NOT_READY",
];

export const TMS_OPERATION_STATUSES: TmsOperationStatus[] = [
  "PENDING",
  "IN_FLIGHT",
  "VERIFIED",
  "AMBIGUOUS",
  "FAILED",
];

export const LANGUAGES = ["en", "hi", "hinglish", "ta"] as const;

export const LANGUAGE_LABELS: Record<string, string> = {
  en: "English",
  hi: "Hindi",
  hinglish: "Hinglish",
  ta: "Tamil",
  unknown: "Unknown",
};

export const REASON_LABELS: Record<string, string> = {
  CUSTOMER_NOT_REACHABLE: "Customer Unreachable",
  ADDRESS_ISSUE: "Address Issue",
  FUTURE_DELIVERY_REQUESTED: "Future Delivery",
  CUSTOMER_REFUSED: "Customer Refused",
  COD_NOT_READY: "COD Not Ready",
};

export const DEFAULT_POLL_INTERVAL_MS = Number(
  import.meta.env.VITE_POLL_INTERVAL_MS || 30000,
);
