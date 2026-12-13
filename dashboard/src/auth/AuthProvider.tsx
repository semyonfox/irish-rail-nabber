import { lazy, Suspense, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";

import { api } from "../graphql/api";
import { AuthContext, type AuthContextValue } from "./AuthContext";

const ClerkAuthProvider = lazy(() => import("./ClerkAuthProvider"));
const noop = async () => {};

function AnonymousAuth({
  loading,
  error = null,
  refreshUser = noop,
  children,
}: {
  loading: boolean;
  error?: string | null;
  refreshUser?: () => Promise<void>;
  children: ReactNode;
}) {
  const value = useMemo<AuthContextValue>(
    () => ({
      user: null,
      signedIn: false,
      loading,
      enabled: false,
      billingEnabled: false,
      error,
      logout: noop,
      refreshUser,
      manageAccount: () => {},
    }),
    [error, loading, refreshUser],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const envKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY as string | undefined;
  // undefined while the server config is loading, null when auth is off
  const [publishableKey, setPublishableKey] = useState<string | null | undefined>(
    envKey || undefined,
  );
  const [configError, setConfigError] = useState<string | null>(null);
  const [billingEnabled, setBillingEnabled] = useState(
    import.meta.env.VITE_POLAR_CHECKOUT_ENABLED === "true",
  );

  const loadConfig = useCallback((): Promise<void> => {
    if (envKey) return Promise.resolve();
    return api.config().then(
      (config) => {
        setPublishableKey(config.clerk_publishable_key ?? null);
        setBillingEnabled(config.billing_enabled === true);
        setConfigError(null);
      },
      () => {
        setPublishableKey(null);
        setBillingEnabled(false);
        setConfigError("Sign-in is temporarily unavailable. Try again in a moment.");
      },
    );
  }, [envKey]);

  useEffect(() => {
    void loadConfig();
  }, [loadConfig]);

  if (publishableKey === undefined) {
    return <AnonymousAuth loading>{children}</AnonymousAuth>;
  }

  if (!publishableKey) {
    return (
      <AnonymousAuth loading={false} error={configError} refreshUser={loadConfig}>
        {children}
      </AnonymousAuth>
    );
  }

  return (
    <Suspense fallback={<AnonymousAuth loading>{children}</AnonymousAuth>}>
      <ClerkAuthProvider publishableKey={publishableKey} billingEnabled={billingEnabled}>
        {children}
      </ClerkAuthProvider>
    </Suspense>
  );
}
