import type { AlertRoute } from "./alerts";

export const pushSupported = false;

export async function pushAllowed() {
  return false;
}

export async function askForPush() {
  return false;
}

export async function pushAddress(): Promise<string> {
  throw new Error("The browser version can't receive alerts.");
}

export function onAlertOpened(_open: (route: AlertRoute) => void) {
  return () => {};
}
