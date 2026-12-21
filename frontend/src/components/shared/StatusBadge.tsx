import { Badge, type BadgeTone } from "@/components/ui/badge";
import type {
  ConversationState,
  ShipmentStatus,
  TmsOperationStatus,
} from "@/types/ops";

const SHIPMENT_STATUS_CONFIG: Record<
  ShipmentStatus | string,
  { label: string; tone: BadgeTone }
> = {
  NDR_OPEN: { label: "NDR Open", tone: "neutral" },
  CONTACTED: { label: "Contacted", tone: "info" },
  REATTEMPT_SCHEDULED: { label: "Reattempt Scheduled", tone: "info" },
  ADDRESS_UPDATED: { label: "Address Updated", tone: "info" },
  PREPAID_LINK_SENT: { label: "Prepaid Link Sent", tone: "purple" },
  DELIVERED_RESCUED: { label: "Delivered (Rescued)", tone: "success" },
  RTO_CONFIRMED: { label: "RTO Confirmed", tone: "danger" },
  OPTED_OUT: { label: "Opted Out (STOP)", tone: "neutral" },
  HUMAN_REVIEW: { label: "Human Review", tone: "warning" },
};

const CONV_STATE_CONFIG: Record<ConversationState | string, { label: string; tone: BadgeTone }> = {
  INIT: { label: "Init", tone: "neutral" },
  CONTACTED: { label: "Contacted", tone: "info" },
  INTENT_DETECTED: { label: "Intent Detected", tone: "info" },
  COLLECTING_INFO: { label: "Collecting Info", tone: "info" },
  VALIDATING: { label: "Validating", tone: "info" },
  AWAITING_CONFIRMATION: { label: "Awaiting Confirmation", tone: "purple" },
  EXECUTING: { label: "Executing TMS", tone: "purple" },
  RESOLVED: { label: "Resolved", tone: "success" },
  HUMAN_REVIEW: { label: "Human Review", tone: "warning" },
  CLOSED: { label: "Closed", tone: "neutral" },
  OPTED_OUT: { label: "Opted Out", tone: "neutral" },
  ACTION_FAILED: { label: "Action Failed", tone: "danger" },
};

const TMS_OP_STATUS_CONFIG: Record<
  TmsOperationStatus | string,
  { label: string; tone: BadgeTone }
> = {
  PENDING: { label: "Pending", tone: "neutral" },
  IN_FLIGHT: { label: "In Progress", tone: "info" },
  VERIFIED: { label: "Verified", tone: "success" },
  AMBIGUOUS: { label: "Ambiguous (Unverified)", tone: "warning" },
  FAILED: { label: "Failed", tone: "danger" },
};

export function ShipmentStatusBadge({ status }: { status: string }) {
  const cfg = SHIPMENT_STATUS_CONFIG[status] ?? { label: status, tone: "neutral" as BadgeTone };
  return <Badge tone={cfg.tone}>{cfg.label}</Badge>;
}

export function ConversationStateBadge({ state }: { state: string }) {
  const cfg = CONV_STATE_CONFIG[state] ?? { label: state, tone: "neutral" as BadgeTone };
  return <Badge tone={cfg.tone}>{cfg.label}</Badge>;
}

export function TmsOperationStatusBadge({ status }: { status: string }) {
  const cfg = TMS_OP_STATUS_CONFIG[status] ?? { label: status, tone: "neutral" as BadgeTone };
  return <Badge tone={cfg.tone}>{cfg.label}</Badge>;
}
