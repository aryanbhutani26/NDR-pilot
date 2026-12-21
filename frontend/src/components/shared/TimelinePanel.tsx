import { Badge } from "@/components/ui/badge";
import { formatISTDateTime } from "@/lib/formatters";
import type { TimelineEventDTO } from "@/types/ops";

const ACTOR_TONE: Record<string, "info" | "success" | "warning" | "neutral" | "purple"> = {
  customer: "info",
  agent: "purple",
  operator: "warning",
  tms: "success",
  worker: "neutral",
  system: "neutral",
};

export function TimelinePanel({ events }: { events: TimelineEventDTO[] }) {
  if (events.length === 0) {
    return (
      <p className="py-6 text-center text-xs text-slate-500">
        No timeline events recorded for this shipment yet.
      </p>
    );
  }

  return (
    <ol className="relative ml-2 space-y-4 border-l border-slate-200 pl-4">
      {events.map((ev) => (
        <li key={ev.id} className="relative">
          <span className="absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full border-2 border-white bg-blue-600" />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs font-semibold text-slate-900">{ev.event_type}</span>
              <Badge tone={ACTOR_TONE[ev.actor] ?? "neutral"}>{ev.actor}</Badge>
              {ev.operation_ref ? (
                <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
                  {ev.operation_ref}
                </span>
              ) : null}
            </div>
            <time className="text-[11px] text-slate-500">{formatISTDateTime(ev.created_at)}</time>
          </div>
          <p className="mt-1 text-xs text-slate-700">{ev.summary}</p>
        </li>
      ))}
    </ol>
  );
}
