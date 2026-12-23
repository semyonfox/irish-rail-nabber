import { useState } from "react";
import { SignUp } from "@clerk/react";
import { useLocation } from "react-router-dom";

import AuthShell from "./AuthShell";
import AuthUnavailable from "./AuthUnavailable";
import { authUrl, returnToFromSearch } from "./redirect";
import { useAuth } from "./useAuth";

export default function RegisterPage() {
  const { enabled } = useAuth();
  const location = useLocation();
  const [returnTo] = useState(() => returnToFromSearch(location.search));

  return (
    <AuthShell
      title="Create an account"
      subtitle="Free accounts include live rail, bus departures and station boards."
      hideHeading={enabled}
    >
      {enabled ? (
        <SignUp
          routing="path"
          path="/register"
          signInUrl={authUrl("/login", returnTo)}
          fallbackRedirectUrl={returnTo}
        />
      ) : (
        <AuthUnavailable action="sign-up" />
      )}
    </AuthShell>
  );
}
