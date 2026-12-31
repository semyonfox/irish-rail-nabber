import { View } from "react-native";

import { delayStatus, type DelayStatus } from "./delay";
import type { Call } from "./journey";
import { usePalette } from "./theme";
import { Card, Copy } from "./ui";

function minuteCount(value: number) {
  return `${Math.abs(value)} ${Math.abs(value) === 1 ? "minute" : "minutes"}`;
}

export function spokenDelay(minutes: number) {
  if (minutes === 0) return "On time";
  return `${minuteCount(minutes)} ${minutes > 0 ? "late" : "early"}`;
}

export function spokenStatus(label: string, delay: number | null) {
  return delay
    ? label.replace(delayStatus(delay).label, spokenDelay(delay))
    : label;
}

function stopStatus(
  call: Call,
  stale: boolean,
  silent: boolean,
): DelayStatus | null {
  if (call.skipped) return { label: "Skipped", tone: "bad" };
  if (call.delay === null) return null;
  if (call.delay === 0 && (stale || silent))
    return { label: "No delay reported", tone: "secondary" };
  return delayStatus(call.delay);
}

export function StopList({
  calls,
  from,
  to,
  position,
  marker,
  stale,
  bus = false,
}: {
  calls: Call[];
  from?: string;
  to?: string;
  position: number;
  marker: string;
  stale: boolean;
  bus?: boolean;
}) {
  const colours = usePalette();
  const accent = bus ? "busDeep" : "brand";
  const start = calls.findIndex((call) => call.id === from);
  // with nothing reported the feed repeats the timetable, so a delay of 0
  // before the first report or at a passed stop doesn't mean on time
  const silent =
    bus || !calls.some(({ event }) => event === "Left" || event === "Arrived");
  const end = calls.findIndex((call, index) => index > start && call.id === to);
  return (
    <Card>
      {calls.map((call, index) => {
        const endpoint = index === start ? "From" : index === end ? "To" : null;
        const here = index === position && !stale;
        const { delay, change, source } = call;
        const unreported = index < position && call.event === "Expected";
        const status = stopStatus(call, stale, silent || unreported);
        const heading = [endpoint, here && marker].filter(Boolean).join(" · ");
        const scheduled = call.scheduled && `Scheduled ${call.scheduled}`;
        const event = call.event && `${call.event} ${call.time}`;
        const accessible = [
          heading,
          call.name,
          scheduled,
          event,
          delay ? spokenDelay(delay) : status?.label,
          source,
          change &&
            `Delay ${change.minutes > 0 ? "increased" : "decreased"} by ${minuteCount(change.minutes)} since ${change.since}`,
        ]
          .filter(Boolean)
          .join(", ");
        return (
          <View
            key={call.order}
            accessible
            accessibilityLabel={accessible}
            style={{
              gap: 4,
              paddingHorizontal: 14,
              paddingVertical: 12,
              borderTopWidth: index === 0 ? 0 : 1,
              borderTopColor: colours.line,
              backgroundColor: endpoint
                ? bus
                  ? colours.busSoft
                  : colours.brandSoft
                : colours.card,
            }}
          >
            {heading ? (
              <Copy variant="small" tone={accent}>
                {heading}
              </Copy>
            ) : null}
            <View
              style={{ flexDirection: "row", alignItems: "center", gap: 8 }}
            >
              {here ? (
                <View
                  style={{
                    width: 10,
                    height: 10,
                    borderRadius: 5,
                    backgroundColor: colours[accent],
                  }}
                />
              ) : null}
              <Copy variant="label" style={{ flex: 1 }}>
                {call.name}
              </Copy>
            </View>
            {scheduled || event ? (
              <View
                style={{
                  flexDirection: "row",
                  flexWrap: "wrap",
                  columnGap: 12,
                }}
              >
                {scheduled ? (
                  <Copy variant="small" tone="secondary">
                    {scheduled}
                  </Copy>
                ) : null}
                {event ? <Copy variant="small">{event}</Copy> : null}
              </View>
            ) : null}
            {status || source ? (
              <View
                style={{
                  flexDirection: "row",
                  flexWrap: "wrap",
                  columnGap: 12,
                  rowGap: 4,
                  alignItems: "center",
                }}
              >
                {status ? (
                  <Copy variant="label" tone={status.tone}>
                    {status.label}
                  </Copy>
                ) : null}
                {source ? (
                  <Copy variant="small" tone="secondary">
                    {source}
                  </Copy>
                ) : null}
                {change ? (
                  <Copy variant="small">
                    {change.minutes > 0 ? "+" : "−"}
                    {Math.abs(change.minutes)} since {change.since}
                  </Copy>
                ) : null}
              </View>
            ) : null}
          </View>
        );
      })}
    </Card>
  );
}
