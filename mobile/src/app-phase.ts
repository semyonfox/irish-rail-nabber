import { AppState, type AppStateStatus } from "react-native";

function isPhase(state: string | null | undefined): state is AppStateStatus {
  return (
    state === "active" ||
    state === "background" ||
    state === "inactive" ||
    state === "unknown" ||
    state === "extension"
  );
}

export function readAppPhase(): AppStateStatus {
  const state = AppState.currentState;
  return isPhase(state) ? state : "active";
}

export function pollingPaused(state: AppStateStatus): boolean {
  return state === "background";
}
