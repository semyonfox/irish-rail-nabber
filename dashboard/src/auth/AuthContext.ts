import { createContext } from "react";
import type { useClerk } from "@clerk/react";

import type { MeUser } from "../graphql/api";

export interface AuthContextValue {
  user: MeUser | null;
  signedIn: boolean;
  loading: boolean;
  // null until sign-in is available. The page sits outside ClerkProvider, so it uses this
  clerk: ReturnType<typeof useClerk> | null;
  billingEnabled: boolean;
  error: string | null;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  manageAccount: () => void;
}

export const AuthContext = createContext<AuthContextValue | null>(null);
