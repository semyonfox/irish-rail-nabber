import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ClerkProvider, useAuth as useClerkAuth, useClerk } from "@clerk/react";
import { useNavigate } from "react-router-dom";

import { api, type MeUser } from "../graphql/api";
import { useTheme } from "../theme";
import { AuthContext, type AuthContextValue } from "./AuthContext";
import { clerkAppearance } from "./clerkAppearance";
import { setTokenGetter } from "./token";

function ClerkIdentityBridge({
  billingEnabled,
  children,
}: {
  billingEnabled: boolean;
  children: ReactNode;
}) {
  const { isLoaded, isSignedIn, userId, getToken, signOut } = useClerkAuth();
  const clerk = useClerk();
  const [user, setUser] = useState<MeUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const requestId = useRef(0);
  const userRef = useRef<MeUser | null>(null);

  const refreshUser = useCallback(async () => {
    const currentRequest = ++requestId.current;
    setLoading(userRef.current === null);
    setError(null);
    try {
      await getToken({ skipCache: true });
      const session = await api.session();
      if (currentRequest !== requestId.current) return;
      userRef.current = session.user;
      setUser(session.user);
      if (!session.user) {
        setError(
          "You’re signed in, but Traein couldn’t finish setting up your account. Try again in a moment.",
        );
      }
    } catch {
      if (currentRequest !== requestId.current) return;
      userRef.current = null;
      setUser(null);
      setError("Traein couldn’t load your account. Check your connection and try again.");
    } finally {
      if (currentRequest === requestId.current) setLoading(false);
    }
  }, [getToken]);

  useEffect(() => {
    if (!isLoaded) return;
    if (!isSignedIn) {
      requestId.current += 1;
      setTokenGetter(null);
      userRef.current = null;
      return;
    }
    setTokenGetter(() => getToken());
    void refreshUser();
    return () => {
      requestId.current += 1;
      setTokenGetter(null);
    };
  }, [getToken, isLoaded, isSignedIn, refreshUser, userId]);

  const value = useMemo<AuthContextValue>(
    () => ({
      user: isSignedIn ? user : null,
      signedIn: isSignedIn === true,
      loading: !isLoaded || (isSignedIn === true && loading),
      enabled: true,
      billingEnabled,
      error: isSignedIn ? error : null,
      logout: async () => {
        await signOut({ redirectUrl: "/" });
        requestId.current += 1;
        setTokenGetter(null);
        userRef.current = null;
        setUser(null);
        setError(null);
      },
      refreshUser,
      manageAccount: () => clerk.openUserProfile(),
    }),
    [billingEnabled, clerk, error, isLoaded, isSignedIn, loading, refreshUser, signOut, user],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

function ClerkBridge({
  billingEnabled,
  children,
}: {
  billingEnabled: boolean;
  children: ReactNode;
}) {
  const { isLoaded, userId } = useClerkAuth();
  const identityKey = isLoaded ? (userId ?? "signed-out") : "loading";

  return (
    <ClerkIdentityBridge key={identityKey} billingEnabled={billingEnabled}>
      {children}
    </ClerkIdentityBridge>
  );
}

export default function ClerkAuthProvider({
  publishableKey,
  billingEnabled,
  children,
}: {
  publishableKey: string;
  billingEnabled: boolean;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  const { theme } = useTheme();

  return (
    <ClerkProvider
      publishableKey={publishableKey}
      routerPush={(to) => navigate(to)}
      routerReplace={(to) => navigate(to, { replace: true })}
      signInUrl="/login"
      signUpUrl="/register"
      signInFallbackRedirectUrl="/"
      signUpFallbackRedirectUrl="/"
      afterSignOutUrl="/"
      appearance={clerkAppearance(theme)}
      localization={{
        signIn: {
          start: {
            title: "Welcome back",
            titleCombined: "Welcome back",
            subtitle: "Log in for delay statistics, history and the rail assistant.",
            subtitleCombined: "Log in for delay statistics, history and the rail assistant.",
          },
          emailCode: {
            title: "Check your email",
            subtitle: "Enter the verification code we sent to your email.",
            formTitle: "Verification code",
            resendButton: "Resend code",
          },
        },
        signUp: {
          start: {
            title: "Create an account",
            titleCombined: "Create an account",
            subtitle: "Free accounts include live rail, bus departures and station boards.",
            subtitleCombined: "Free accounts include live rail, bus departures and station boards.",
          },
          emailCode: {
            title: "Check your email",
            subtitle: "Enter the verification code we sent to your email.",
            formTitle: "Verification code",
            formSubtitle: "Use the code in the email to finish creating your account.",
            resendButton: "Resend code",
          },
        },
      }}
    >
      <ClerkBridge billingEnabled={billingEnabled}>{children}</ClerkBridge>
    </ClerkProvider>
  );
}
