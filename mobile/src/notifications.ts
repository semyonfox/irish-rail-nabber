import Constants from "expo-constants";
import * as Notifications from "expo-notifications";
import { z } from "zod";

import type { AlertRoute } from "./alerts";

const project = z
  .object({ eas: z.object({ projectId: z.uuid() }) })
  .safeParse(Constants.expoConfig?.extra);

// expo only hands out push addresses to a build that names its project
export const pushSupported = project.success;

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
    importance: Notifications.AndroidImportance.HIGH,
  });
  return (await Notifications.requestPermissionsAsync()).granted;
}

export async function pushAddress() {
  if (!project.success) throw new Error("This build can't receive alerts.");
  const { projectId } = project.data.eas;
  const token = await Notifications.getExpoPushTokenAsync({ projectId });
  return token.data;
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
