export type DelayTone = "ok" | "neutral" | "warn" | "bad" | "muted";

// status ramp: color only when something is wrong.
// <=5 min counts as running to time (matches the "within 5 min" copy).
export function delayTone(minutes: number | null | undefined): DelayTone {
  if (minutes == null) return "muted";
  if (minutes <= 0) return "ok";
  if (minutes <= 5) return "neutral";
  if (minutes < 15) return "warn";
  return "bad";
}

export function delayLabel(minutes: number | null | undefined, precise = false): string {
  if (minutes == null || !Number.isFinite(minutes)) return "Delay unknown";
  const rounded = Number(minutes.toFixed(precise ? 1 : 0));
  if (rounded === 0) return "On time";
  return `${Math.abs(rounded)} min ${rounded < 0 ? "early" : "late"}`;
}

export function shortDelay(minutes: number | null | undefined, precise = false): string {
  if (minutes == null || !Number.isFinite(minutes)) return "Unknown";
  const rounded = minutes.toFixed(precise ? 1 : 0);
  if (Number(rounded) === 0) return "On time";
  return minutes < 0 ? `${rounded.slice(1)} min early` : `+${rounded} min`;
}

export function formatTime(time: string | null | undefined): string {
  if (!time) return "-";
  return time.slice(0, 5);
}

// rail timestamps are UTC without a zone, which Date would read as local time
export function parseRailTimestamp(value: string): Date {
  return new Date(`${value}Z`);
}

export function formatPct(value: number | null | undefined): string {
  if (value == null) return "-";
  return `${value.toFixed(1)}%`;
}

// CSS custom properties keep SVG charts and HTML tooltips in the active theme.
export const CHART = {
  series1: "var(--chart-series-1)",
  series2: "var(--chart-series-2)",
  volume: "var(--chart-volume)",
  grid: "var(--chart-grid)",
  axis: "var(--chart-axis)",
  surface: "var(--chart-surface)",
  border: "var(--chart-border)",
  ink: "var(--chart-ink)",
  ink2: "var(--chart-ink-2)",
} as const;

export const CHART_TOOLTIP_STYLE = {
  backgroundColor: CHART.surface,
  border: `1px solid ${CHART.border}`,
  borderRadius: 12,
  boxShadow: "var(--chart-tooltip-shadow)",
  color: CHART.ink,
  fontSize: 12.5,
  padding: "8px 12px",
} as const;
