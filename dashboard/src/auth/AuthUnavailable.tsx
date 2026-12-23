import { useAuth } from "./useAuth";

export default function AuthUnavailable({ action }: { action: "sign-in" | "sign-up" }) {
  const { loading, error, refreshUser } = useAuth();

  if (error) {
    return (
      <div className="tone-block px-4 py-4 text-[14px]" data-tone="bad">
        <p>{error}</p>
        <button type="button" onClick={() => void refreshUser()} className="btn btn-quiet mt-3">
          Try again
        </button>
      </div>
    );
  }

  const label = action === "sign-in" ? "Sign-in" : "Sign-up";
  return (
    <p className="tone-block px-4 py-3 text-[14px]">
      {loading ? `Loading ${action}…` : `${label} isn’t configured on this server yet.`}
    </p>
  );
}
