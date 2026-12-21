import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api";

export function createAppQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: (failureCount, error) => {
          if (error instanceof ApiError && (error.isUnauthorized || error.status === 404)) {
            return false;
          }
          return failureCount < 1;
        },
        staleTime: 10000,
        refetchOnWindowFocus: false,
      },
    },
  });
}
