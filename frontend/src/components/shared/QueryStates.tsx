import { AlertTriangle, Inbox, Loader2, ShieldAlert } from "lucide-react";
import { ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/hooks/useAuth";

export function LoadingState({ label = "Loading operational data..." }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 rounded-lg border border-slate-200 bg-white p-10 text-sm text-slate-600">
      <Loader2 className="h-4 w-4 animate-spin text-blue-600" />
      <span>{label}</span>
    </div>
  );
}

export function EmptyState({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 bg-white p-10 text-center">
      <Inbox className="h-8 w-8 text-slate-400" />
      <h3 className="mt-3 text-sm font-semibold text-slate-900">{title}</h3>
      <p className="mt-1 max-w-md text-xs text-slate-500">{description}</p>
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry?: () => void;
}) {
  const { signOut } = useAuth();
  const isAuth = error instanceof ApiError && error.isUnauthorized;
  const isTimeout = error instanceof ApiError && error.isTimeout;
  const message = error instanceof Error ? error.message : "Failed to load data from backend API";

  return (
    <div
      role="alert"
      className="flex flex-col items-start gap-3 rounded-lg border border-rose-200 bg-rose-50 p-5 text-sm text-rose-900"
    >
      <div className="flex items-center gap-2 font-semibold">
        {isAuth ? (
          <ShieldAlert className="h-4 w-4 text-rose-700" />
        ) : (
          <AlertTriangle className="h-4 w-4 text-rose-700" />
        )}
        <span>
          {isAuth
            ? "Unauthorized Operations Token (401)"
            : isTimeout
              ? "Request Timed Out"
              : "Operational API Error"}
        </span>
      </div>
      <p className="text-xs text-rose-800">{message}</p>
      <div className="flex gap-2">
        {isAuth ? (
          <Button variant="danger" size="sm" onClick={signOut}>
            Re-enter Operator Credentials
          </Button>
        ) : null}
        {onRetry ? (
          <Button variant="outline" size="sm" onClick={onRetry}>
            Retry Request
          </Button>
        ) : null}
      </div>
    </div>
  );
}

export function PaginationControls({
  page,
  pageSize,
  total,
  hasNext,
  onPageChange,
}: {
  page: number;
  pageSize: number;
  total: number;
  hasNext: boolean;
  onPageChange: (nextPage: number) => void;
}) {
  const start = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const end = Math.min(page * pageSize, total);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-white px-4 py-2.5 text-xs text-slate-600">
      <span>
        Showing <strong className="text-slate-900">{start}</strong>–
        <strong className="text-slate-900">{end}</strong> of{" "}
        <strong className="text-slate-900">{total}</strong>
      </span>
      <div className="flex items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={page <= 1}
          onClick={() => onPageChange(page - 1)}
        >
          Previous
        </Button>
        <span className="px-1 font-medium text-slate-800">Page {page}</span>
        <Button
          variant="outline"
          size="sm"
          disabled={!hasNext}
          onClick={() => onPageChange(page + 1)}
        >
          Next
        </Button>
      </div>
    </div>
  );
}
