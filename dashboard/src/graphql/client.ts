import { Client, cacheExchange, fetchExchange } from "urql";

import { authHeaders } from "../auth/token";

// use the same /graphql path in both environments. Vite proxies it in dev and nginx in production
const url = import.meta.env.VITE_GRAPHQL_URL || "/graphql";

export function createClient() {
  return new Client({
    url,
    exchanges: [cacheExchange, fetchExchange],
    fetchOptions: {
      credentials: "include",
      method: "POST",
    },
    // ask Clerk for the current token on every request because session tokens expire
    fetch: async (input, init) => {
      const headers = new Headers(init?.headers);
      for (const [name, value] of Object.entries(await authHeaders())) {
        headers.set(name, value);
      }
      return fetch(input, { ...init, headers });
    },
    preferGetMethod: false,
  });
}
