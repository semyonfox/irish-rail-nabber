import { useCallback, useState } from "react";
import { useLocation } from "react-router-dom";

import AuthShell from "./AuthShell";
import AuthUnavailable from "./AuthUnavailable";
import { authUrl, returnToFromSearch } from "./redirect";
import { useAuth } from "./useAuth";

export default function RegisterPage() {
  const { clerk } = useAuth();
  const location = useLocation();
  const [returnTo] = useState(() => returnToFromSearch(location.search));
  const showForm = useCallback(
    (node: HTMLDivElement) => {
      clerk?.mountSignUp(node, {
        routing: "path",
        path: "/register",
        signInUrl: authUrl("/login", returnTo),
        fallbackRedirectUrl: returnTo,
      });
      return () => clerk?.unmountSignUp(node);
    },
    [clerk, returnTo],
  );

  return (
    <AuthShell
      title="Create an account"
      subtitle="Free accounts include live rail, bus departures and station boards."
      hideHeading={clerk !== null}
    >
      {clerk ? <div ref={showForm} /> : <AuthUnavailable action="sign-up" />}
    </AuthShell>
  );
}
