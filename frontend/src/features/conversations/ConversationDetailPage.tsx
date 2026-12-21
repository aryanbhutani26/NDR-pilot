import { useState } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Bot, PauseCircle, PlayCircle, Send, User, UserCheck } from "lucide-react";
import { useForm } from "react-hook-form";
import { Link, useParams } from "react-router-dom";
import { z } from "zod";
import { ErrorState, LoadingState } from "@/components/shared/QueryStates";
import { ConversationStateBadge, ShipmentStatusBadge } from "@/components/shared/StatusBadge";
import { TimelinePanel } from "@/components/shared/TimelinePanel";
import { TmsOperationsTable } from "@/components/shared/TmsOperationsTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Alert, ConfirmDialog } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/input";
import { useAuth } from "@/hooks/useAuth";
import { opsApi } from "@/lib/api";
import { LANGUAGE_LABELS, REASON_LABELS } from "@/lib/constants";
import { formatINR, formatISTDateTime } from "@/lib/formatters";
import type { MessageDTO } from "@/types/ops";

const replySchema = z.object({
  text: z.string().trim().min(1, "Please enter a reply message before sending."),
});

type ReplyFormValues = z.infer<typeof replySchema>;

function MessageBubble({ message }: { message: MessageDTO }) {
  const isCustomer = message.sender === "customer";
  const isOperator = message.sender === "operator";
  const isSystem = message.sender === "system";

  return (
    <div
      className={cn(
        "flex flex-col gap-1 rounded-lg border p-3 text-sm",
        isCustomer && "mr-8 border-slate-200 bg-white",
        message.sender === "agent" && "ml-8 border-blue-200 bg-blue-50/70",
        isOperator && "ml-8 border-amber-300 bg-amber-50/80",
        isSystem && "border-slate-200 bg-slate-100 text-xs",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-1.5 font-semibold">
          {isCustomer ? (
            <>
              <User className="h-3.5 w-3.5 text-slate-600" />
              <span className="text-slate-800">Customer</span>
            </>
          ) : isOperator ? (
            <>
              <UserCheck className="h-3.5 w-3.5 text-amber-700" />
              <span className="text-amber-900">Human Operator</span>
            </>
          ) : (
            <>
              <Bot className="h-3.5 w-3.5 text-blue-700" />
              <span className="text-blue-900">
                {isSystem ? "System" : "Automated NDR Agent"}
              </span>
            </>
          )}
          {message.language ? (
            <Badge tone="neutral">{LANGUAGE_LABELS[message.language] ?? message.language}</Badge>
          ) : null}
        </div>
        <time className="text-[11px] text-slate-500">{formatISTDateTime(message.created_at)}</time>
      </div>
      <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-900">
        {message.content}
      </p>
    </div>
  );
}

export function ConversationDetailPage() {
  const { conversationId = "" } = useParams<{ conversationId: string }>();
  const { session } = useAuth();
  const token = session?.token ?? "";
  const operatorId = session?.operatorId ?? "";
  const queryClient = useQueryClient();

  const [confirmReleaseOpen, setConfirmReleaseOpen] = useState(false);
  const [replySuccessNote, setReplySuccessNote] = useState<string | null>(null);

  const detailQuery = useQuery({
    queryKey: ["ops-conversation-detail", conversationId],
    queryFn: () => opsApi.getConversationDetail(token, conversationId),
    enabled: Boolean(token && conversationId),
  });

  const invalidateAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["ops-conversation-detail", conversationId] }),
      queryClient.invalidateQueries({ queryKey: ["ops-conversations"] }),
      queryClient.invalidateQueries({ queryKey: ["ops-metrics"] }),
    ]);
  };

  const takeoverMutation = useMutation({
    mutationFn: () => opsApi.takeoverConversation(token, conversationId, operatorId),
    onSuccess: invalidateAll,
  });

  const releaseMutation = useMutation({
    mutationFn: () => opsApi.releaseConversation(token, conversationId, operatorId),
    onSuccess: async () => {
      setConfirmReleaseOpen(false);
      await invalidateAll();
    },
  });

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors },
  } = useForm<ReplyFormValues>({
    resolver: zodResolver(replySchema),
    defaultValues: { text: "" },
  });

  const replyMutation = useMutation({
    mutationFn: (values: ReplyFormValues) =>
      opsApi.sendOperatorReply(token, conversationId, operatorId, values.text),
    onSuccess: async () => {
      reset({ text: "" });
      setReplySuccessNote("Operator message delivered and recorded in timeline.");
      await invalidateAll();
    },
    onError: () => {
      setReplySuccessNote(null);
    },
  });

  if (detailQuery.isLoading) {
    return <LoadingState label="Loading conversation details..." />;
  }
  if (detailQuery.isError) {
    return <ErrorState error={detailQuery.error} onRetry={() => detailQuery.refetch()} />;
  }
  const data = detailQuery.data;
  if (!data) return null;

  const { conversation, shipment, messages, operations, timeline } = data;
  const sortedMessages = [...messages].sort(
    (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime(),
  );

  return (
    <div className="space-y-5">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <Link
            to="/conversations"
            className="inline-flex items-center gap-1 text-xs font-medium text-blue-600 hover:underline"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to Conversations
          </Link>
          <h1 className="font-mono text-base font-semibold text-slate-900">
            {conversation.awb}
          </h1>
          <ConversationStateBadge state={conversation.state} />
          {conversation.human_takeover ? (
            <Badge tone="warning">
              <PauseCircle className="h-3 w-3" />
              Automation Paused
            </Badge>
          ) : (
            <Badge tone="info">Automation Active</Badge>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!conversation.human_takeover ? (
            <Button
              variant="primary"
              size="sm"
              disabled={takeoverMutation.isPending}
              onClick={() => takeoverMutation.mutate()}
            >
              <UserCheck className="h-3.5 w-3.5" />
              {takeoverMutation.isPending ? "Taking Over..." : "Take Over Conversation"}
            </Button>
          ) : (
            <Button
              variant="outline"
              size="sm"
              disabled={releaseMutation.isPending}
              onClick={() => setConfirmReleaseOpen(true)}
            >
              <PlayCircle className="h-3.5 w-3.5" />
              Release to Automation
            </Button>
          )}
        </div>
      </div>

      {/* Takeover Status Banner */}
      {conversation.human_takeover ? (
        <Alert tone="warning" title="Human Takeover Active — Automated Messaging Paused">
          Automated agent replies and automated TMS executions are paused. Operator{" "}
          <strong>{conversation.assigned_operator ?? operatorId}</strong> is in control of this
          conversation.
        </Alert>
      ) : null}

      {takeoverMutation.isError ? (
        <Alert tone="danger" title="Takeover Failed">
          {takeoverMutation.error instanceof Error
            ? takeoverMutation.error.message
            : "Failed to take over conversation."}
        </Alert>
      ) : null}

      {releaseMutation.isError ? (
        <Alert tone="danger" title="Release Failed">
          {releaseMutation.error instanceof Error
            ? releaseMutation.error.message
            : "Failed to release conversation."}
        </Alert>
      ) : null}

      <div className="grid gap-5 lg:grid-cols-12">
        {/* Left: Chat Thread + Operator Reply */}
        <div className="space-y-4 lg:col-span-7">
          <Card>
            <CardHeader
              title="Conversation Transcript"
              description={`${sortedMessages.length} message(s) in chronological order (IST)`}
            />
            <CardContent className="space-y-3 bg-slate-50/50">
              {sortedMessages.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-500">
                  No messages exchanged yet.
                </p>
              ) : (
                sortedMessages.map((msg) => <MessageBubble key={msg.id} message={msg} />)
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader
              title="Operator Reply Composer"
              description={
                conversation.human_takeover
                  ? `Replying as ${operatorId}. Sending requires API confirmation.`
                  : "Take over this conversation first to pause automation and send a manual reply."
              }
            />
            <CardContent className="space-y-3">
              {replySuccessNote ? (
                <Alert tone="success" title="Message Sent">
                  {replySuccessNote}
                </Alert>
              ) : null}

              {replyMutation.isError ? (
                <Alert tone="danger" title="Failed to Send Reply">
                  {replyMutation.error instanceof Error
                    ? replyMutation.error.message
                    : "Message could not be sent."}
                </Alert>
              ) : null}

              <form
                onSubmit={handleSubmit((values) => {
                  setReplySuccessNote(null);
                  replyMutation.mutate(values);
                })}
                className="space-y-2.5"
              >
                <Textarea
                  rows={3}
                  placeholder={
                    conversation.human_takeover
                      ? "Write a clear, policy-compliant reply to the customer..."
                      : "Click 'Take Over Conversation' above to enable manual replies."
                  }
                  disabled={!conversation.human_takeover || replyMutation.isPending}
                  {...register("text")}
                />
                {errors.text ? (
                  <p className="text-xs text-rose-600">{errors.text.message}</p>
                ) : null}

                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] text-slate-500">
                    Never promise discounts, refunds, or free delivery.
                  </span>
                  <Button
                    type="submit"
                    size="sm"
                    disabled={!conversation.human_takeover || replyMutation.isPending}
                  >
                    <Send className="h-3.5 w-3.5" />
                    {replyMutation.isPending ? "Sending..." : "Send Operator Reply"}
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>
        </div>

        {/* Right: Structured Context, TMS Operations & Timeline */}
        <div className="space-y-4 lg:col-span-5">
          <Card>
            <CardHeader title="Workflow & Shipment Context" />
            <CardContent className="space-y-2 text-xs">
              <div className="flex justify-between">
                <span className="text-slate-500">AWB</span>
                <Link
                  to={`/shipments/${encodeURIComponent(shipment.awb)}`}
                  className="font-mono font-medium text-blue-600 hover:underline"
                >
                  {shipment.awb}
                </Link>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Shipment Status</span>
                <ShipmentStatusBadge status={shipment.current_status} />
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Brand / COD</span>
                <span className="font-medium text-slate-900">
                  {shipment.brand} · {formatINR(shipment.cod_amount)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">NDR Reason</span>
                <span className="font-medium text-slate-900">
                  {shipment.latest_reason_code
                    ? (REASON_LABELS[shipment.latest_reason_code] ?? shipment.latest_reason_code)
                    : "—"}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Detected Intent</span>
                <span className="font-mono text-slate-900">
                  {conversation.active_intent ?? "None yet"}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Language</span>
                <span className="font-medium text-slate-900">
                  {conversation.detected_language
                    ? (LANGUAGE_LABELS[conversation.detected_language] ??
                      conversation.detected_language)
                    : "—"}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Reminders Sent</span>
                <span className="font-medium text-slate-900">{conversation.reminder_count} / 1</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Masked Phone</span>
                <span className="font-mono text-slate-900">{shipment.customer_phone_masked}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Location</span>
                <span className="text-slate-900">
                  {shipment.address_city} ({shipment.address_pincode})
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">Conversation Cost</span>
                <span className="font-mono text-slate-900">
                  {formatINR(conversation.cost_inr)} ({conversation.cost_source})
                </span>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader
              title="TMS Operations"
              description="Ambiguous writes stay highlighted until verified."
            />
            <CardContent>
              <TmsOperationsTable operations={operations} />
            </CardContent>
          </Card>

          <Card>
            <CardHeader title="Shipment & Audit Timeline" />
            <CardContent>
              <TimelinePanel events={timeline} />
            </CardContent>
          </Card>
        </div>
      </div>

      <ConfirmDialog
        open={confirmReleaseOpen}
        title="Release Conversation to Automation?"
        description="Releasing this conversation allows the automated NDR agent to process future inbound customer messages. Ensure all manual guidance is complete."
        confirmLabel="Confirm Release"
        isPending={releaseMutation.isPending}
        onConfirm={() => releaseMutation.mutate()}
        onCancel={() => setConfirmReleaseOpen(false)}
      />
    </div>
  );
}
