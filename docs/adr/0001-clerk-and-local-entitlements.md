# ADR-0001. Clerk sessions and local entitlements

Clerk issues short-lived RS256 session JWTs. The API verifies them against the
instance's JWKS and attaches the Clerk identity to an app-side user. Clerk owns
sign-in and sign-up. The app account owns roles and billing, so Polar can update
entitlements independently of the identity provider.
