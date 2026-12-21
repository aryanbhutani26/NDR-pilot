import { Alert } from "@/components/ui/dialog";
import { TmsOperationStatusBadge } from "@/components/shared/StatusBadge";
import { formatISTDateTime } from "@/lib/formatters";
import type { TmsOperationDTO } from "@/types/ops";

export function TmsOperationsTable({ operations }: { operations: TmsOperationDTO[] }) {
  if (operations.length === 0) {
    return (
      <p className="py-4 text-center text-xs text-slate-500">
        No TMS write-back operations recorded yet.
      </p>
    );
  }

  const hasAmbiguous = operations.some((op) => op.status === "AMBIGUOUS");

  return (
    <div className="space-y-3">
      {hasAmbiguous ? (
        <Alert tone="warning" title="Ambiguous TMS Operation Detected">
          One or more TMS writes lost their response and remain unverified. Do not treat these as
          confirmed or issue duplicate mutations; inspect TMS state before manual resolution.
        </Alert>
      ) : null}

      <div className="overflow-x-auto">
        <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
          <thead className="bg-slate-50 text-slate-600">
            <tr>
              <th className="px-3 py-2 font-medium">Type</th>
              <th className="px-3 py-2 font-medium">Status</th>
              <th className="px-3 py-2 font-medium">Operation Ref</th>
              <th className="px-3 py-2 font-medium">Attempts</th>
              <th className="px-3 py-2 font-medium">Verified / Updated</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 bg-white">
            {operations.map((op) => (
              <tr key={op.id} className={op.status === "AMBIGUOUS" ? "bg-amber-50/40" : undefined}>
                <td className="px-3 py-2 font-medium text-slate-900">{op.operation_type}</td>
                <td className="px-3 py-2">
                  <TmsOperationStatusBadge status={op.status} />
                </td>
                <td className="px-3 py-2 font-mono text-[11px] text-slate-700">
                  {op.tms_operation_ref ?? "Pending / Unassigned"}
                </td>
                <td className="px-3 py-2 text-slate-700">{op.attempt_count}</td>
                <td className="px-3 py-2 text-slate-600">
                  {op.verified_at
                    ? formatISTDateTime(op.verified_at)
                    : formatISTDateTime(op.created_at)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
