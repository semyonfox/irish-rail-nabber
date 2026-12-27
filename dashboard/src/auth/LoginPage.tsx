import { useCallback, useState } from "react";
import { useLocation } from "react-router-dom";

import AuthShell from "./AuthShell";
import AuthUnavailable from "./AuthUnavailable";
import { authUrl, returnToFromSearch } from "./redirect";
import { useAuth } from "./useAuth";

export default function LoginPage() {
  const { clerk } = useAuth();
  const location = useLocation();
  const [returnTo] = useState(() => returnToFromSearch(location.search));
  const showForm = useCallback(
    (node: HTMLDivElement) => {
      clerk?.mountSignIn(node, {
        routing: "path",
        path: "/login",
        signUpUrl: authUrl("/register", returnTo),
        fallbackRedirectUrl: returnTo,
      });
      return () => clerk?.unmountSignIn(node);
    },
    [clerk, returnTo],
  );

  return (
    <AuthShell
      title="Welcome back"
      subtitle="Log in for delay statistics, history and the rail assistant."
      hideHeading={clerk !== null}
    >
      {clerk ? <div ref={showForm} /> : <AuthUnavailable action="sign-in" />}
    </AuthShell>
  );
}
