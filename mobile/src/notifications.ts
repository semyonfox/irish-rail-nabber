import Constants from "expo-constants";
import { Platform } from "react-native";
import * as Notifications from "expo-notifications";
import { AndroidImportance } from "expo-notifications";
import { z } from "zod";

import type { AlertRoute } from "./alerts";

// google only hands out push addresses to a build that carries its firebase file
export const pushSupported =
  Platform.OS === "android" &&
  Boolean(Constants.expoConfig?.android?.googleServicesFile);

const channel = "trip-alerts";
const payload = z.object({
  mode: z.enum(["rail", "bus"]),
  from: z.string().min(1),
  to: z.string().min(1),
});

// without a handler a notice that arrives while the app is open is dropped
Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowBanner: true,
    shouldShowList: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
  }),
});

export async function pushAllowed() {
  return (await Notifications.getPermissionsAsync()).granted;
}

export async function askForPush() {
  // android 13 only shows its permission prompt once a channel exists
  await Notifications.setNotificationChannelAsync(channel, {
    name: "Trip alerts",
    description: "Delays and cancellations on your saved trips",
    importance: AndroidImportance.HIGH,
  });
  return (await Notifications.requestPermissionsAsync()).granted;
}

export async function pushAddress() {
  try {
    const token = await Notifications.getDevicePushTokenAsync();
    return z.string().min(1).parse(token.data);
  } catch (error) {
    console.warn("no push address", error);
    throw new Error(
      "Google didn't give this phone an address for alerts, so they can't be turned on. Check that you're online and Google Play services is up to date, then try again.",
    );
  }
}

export function onAlertOpened(open: (route: AlertRoute) => void) {
  function handle(response: Notifications.NotificationResponse | null) {
    const route = payload.safeParse(response?.notification.request.content.data);
    if (!route.success) return;
    // the last response survives restarts of this screen, so use it once
    Notifications.clearLastNotificationResponse();
    open(route.data);
  }
  handle(Notifications.getLastNotificationResponse());
  const subscription =
    Notifications.addNotificationResponseReceivedListener(handle);
  return () => subscription.remove();
}
