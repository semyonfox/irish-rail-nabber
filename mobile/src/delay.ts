export type DelayStatus = {
  label: string;
  tone: "secondary" | "ok" | "warn" | "bad";
};

// same steps as the website's delayTone, up to 5 minutes counts as to time
export function delayTone(minutes: number): DelayStatus["tone"] {
  if (minutes <= 0) return "ok";
  if (minutes <= 5) return "secondary";
  return minutes < 15 ? "warn" : "bad";
}

export function delayStatus(minutes: number): DelayStatus {
  const label =
    minutes > 0
      ? `+${minutes} min`
      : minutes < 0
        ? `${Math.abs(minutes)} min early`
        : "On time";
  return { label, tone: delayTone(minutes) };
}
