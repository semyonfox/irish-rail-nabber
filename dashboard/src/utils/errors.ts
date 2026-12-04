import type { CombinedError } from "urql";

export function isAuthError(error: CombinedError | null | undefined) {
  if (!error) return false;
  if (error.response?.status === 401) return true;
  return error.graphQLErrors.some((item) => /authentication required/i.test(item.message));
}
