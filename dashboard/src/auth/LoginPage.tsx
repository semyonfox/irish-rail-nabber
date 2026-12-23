import { useState } from "react";
import { SignIn } from "@clerk/react";
import { useLocation } from "react-router-dom";

import AuthShell from "./AuthShell";
import AuthUnavailable from "./AuthUnavailable";
import { authUrl, returnToFromSearch } from "./redirect";
import { useAuth } from "./useAuth";

export default function LoginPage() {
  const { enabled } = useAuth();
  const location = useLocation();
  const [returnTo] = useState(() => returnToFromSearch(location.search));

  return (
    <AuthShell
      title="Welcome back"
      subtitle="Log in for delay statistics, history and the rail assistant."
      hideHeading={enabled}
    >
      {enabled ? (
        <SignIn
          routing="path"
          path="/login"
          signUpUrl={authUrl("/register", returnTo)}
          fallbackRedirectUrl={returnTo}
        />
      ) : (
        <AuthUnavailable action="sign-in" />
      )}
    </AuthShell>
  );
}
