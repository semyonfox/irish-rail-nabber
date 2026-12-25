import {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ClerkProvider, useAuth as useClerkAuth, useClerk } from "@clerk/react";
import { useNavigate } from "react-router-dom";

import { api, type MeUser } from "../graphql/api";
import { useTheme } from "../theme";
import { AuthContext, type AuthContextValue } from "./AuthContext";
import { clerkAppearance } from "./clerkAppearance";
import { setTokenGetter } from "./token";

const noop = async () => {};

const checkingSession: AuthContextValue = {
  user: null,
  signedIn: false,
  loading: true,
  clerk: null,
  billingEnabled: false,
  error: null,
  logout: noop,
  refreshUser: noop,
  manageAccount: () => {},
};

type Publish = (identity: string, value: AuthContextValue) => void;

// link the Clerk session to the app account that holds the plan role and billing state
function ClerkIdentityBridge({
  identity,
  billingEnabled,
  publish,
}: {
  identity: string;
  billingEnabled: boolean;
  publish: Publish;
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
      // Refresh the Clerk bearer token before reloading the local Polar plan.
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
      clerk,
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

  useLayoutEffect(() => publish(identity, value), [identity, publish, value]);
  return null;
}

function ClerkBridge({ billingEnabled, publish }: { billingEnabled: boolean; publish: Publish }) {
  const { isLoaded, userId } = useClerkAuth();
  const identity = isLoaded ? (userId ?? "signed-out") : "loading";

  // the key drops the account state held for one Clerk identity before the next one loads
  return (
    <ClerkIdentityBridge
      key={identity}
      identity={identity}
      billingEnabled={billingEnabled}
      publish={publish}
    />
  );
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const { theme } = useTheme();
  const envKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY as string | undefined;
  // undefined while the server config is loading, null when auth is off
  const [publishableKey, setPublishableKey] = useState<string | null | undefined>(
    envKey || undefined,
  );
  const [configError, setConfigError] = useState<string | null>(null);
  const [billingEnabled, setBillingEnabled] = useState(
    import.meta.env.VITE_POLAR_CHECKOUT_ENABLED === "true",
  );

  const [session, setSession] = useState({ identity: "loading", value: checkingSession, page: 0 });

  // the page stays mounted while Clerk loads, but leaving a known identity remounts
  // it, so nobody sees the previous user's role or cache
  const publish = useCallback<Publish>((identity, value) => {
    setSession((last) => ({
      identity,
      value,
      page: last.identity === "loading" || last.identity === identity ? last.page : last.page + 1,
    }));
  }, []);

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

  const withoutClerk = useMemo<AuthContextValue>(
    () => ({ ...checkingSession, loading: false, error: configError, refreshUser: loadConfig }),
    [configError, loadConfig],
  );

  return (
    <>
      <AuthContext.Provider value={publishableKey === null ? withoutClerk : session.value}>
        <Fragment key={session.page}>{children}</Fragment>
      </AuthContext.Provider>
      {publishableKey ? (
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
                subtitleCombined:
                  "Free accounts include live rail, bus departures and station boards.",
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
          <ClerkBridge billingEnabled={billingEnabled} publish={publish} />
        </ClerkProvider>
      ) : null}
    </>
  );
}
