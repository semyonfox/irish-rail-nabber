export type DelayStatus = {
  label: string;
  tone: "secondary" | "ok" | "warn" | "bad";
};

export function delayStatus(minutes: number): DelayStatus {
  if (minutes > 0) {
    return {
      label: `+${minutes} min`,
      tone: minutes >= 15 ? "bad" : "warn",
    };
  }
  if (minutes < 0)
    return {
      label: `${Math.abs(minutes)} min early`,
      tone: "secondary",
    };
  return { label: "On time", tone: "ok" };
}
