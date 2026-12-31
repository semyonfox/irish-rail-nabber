import { useCallback, useState } from "react";
import { AppState, Linking, View } from "react-native";
import { useFocusEffect } from "expo-router";

import {
  alertError,
  alertRoute,
  dayNames,
  defaultSettings,
  deleteAlert,
  findAlert,
  insideQuietHours,
  loadAlerts,
  names,
  saveAlert,
  setQuietHours,
  suggestedDays,
  turnOffAlerts,
  useAlerts,
  type AlertDevice,
  type AlertSettings,
} from "./alerts";
import { parseTime } from "./arrive-by";
import { askForPush, pushAllowed } from "./notifications";
import type { Trip } from "./saved-trips";
import { useApi } from "./session";
import { Button, Copy, Field, Notice } from "./ui";

const wrap = { flexDirection: "row", flexWrap: "wrap", gap: 8 } as const;
const badTimes = "Enter two different 24-hour times, for example 07:00.";

function readTimes(startsAt: string, endsAt: string) {
  const start = parseTime(startsAt);
  const end = parseTime(endsAt);
  return start && end && start !== end ? { start, end } : null;
}

function Times({
  labels,
  values,
  onChange,
}: {
  labels: [string, string];
  values: [string, string];
  onChange: (values: [string, string]) => void;
}) {
  const [start, end] = values;
  return (
    <View style={{ flexDirection: "row", gap: 12 }}>
      {labels.map((label, index) => (
        <View key={label} style={{ flex: 1 }}>
          <Field
            label={label}
            value={values[index]}
            keyboardType="number-pad"
            returnKeyType="done"
            selectTextOnFocus
            onChangeText={(text) =>
              onChange(index === 0 ? [text, end] : [start, text])
            }
          />
        </View>
      ))}
    </View>
  );
}

function Problem({ children }: { children: string }) {
  return (
    <Copy variant="small" tone="bad" accessibilityLiveRegion="polite">
      {children}
    </Copy>
  );
}

const defaultQuiet = { quietStartsAt: "22:00", quietEndsAt: "07:00" };

function Setup({
  saved,
  departure,
  device,
  busy,
  onSave,
  onCancel,
}: {
  saved?: AlertSettings;
  departure?: string;
  device?: AlertDevice;
  busy: boolean;
  onSave: (settings: AlertSettings) => void;
  onCancel: () => void;
}) {
  const initial = saved ?? defaultSettings(departure);
  const [days, setDays] = useState(initial.days);
  const [train, setTrain] = useState(saved ? undefined : departure);
  const [late, setLate] = useState(initial.minDelayMinutes);
  const [window, setWindow] = useState<[string, string]>([
    initial.startsAt,
    initial.endsAt,
  ]);
  const [problem, setProblem] = useState<string>();
  const times = readTimes(...window);
  const quiet = device ?? defaultQuiet;

  function save() {
    if (!days.length) return setProblem("Choose at least one day.");
    if (!times) return setProblem(badTimes);
    onSave({
      days: [...days].sort((a, b) => a - b),
      startsAt: times.start,
      endsAt: times.end,
      minDelayMinutes: late,
    });
  }

  return (
    <View style={{ gap: 14 }}>
      <View style={{ gap: 6 }}>
        <Copy variant="label" tone="secondary">
          Days
        </Copy>
        <View style={wrap}>
          {names.map((name, index) => {
            const day = index + 1;
            const selected = days.includes(day);
            return (
              <Button
                key={name}
                label={name}
                selected={selected}
                onPress={() => {
                  setProblem(undefined);
                  setTrain(undefined);
                  setDays(
                    selected
                      ? days.filter((item) => item !== day)
                      : [...days, day],
                  );
                }}
              />
            );
          })}
        </View>
      </View>
      <View style={{ gap: 6 }}>
        <Times
          labels={["Leaving from", "Until"]}
          values={window}
          onChange={(values) => {
            setProblem(undefined);
            setWindow(values);
            const next = readTimes(...values);
            if (train && next)
              setDays(
                suggestedDays(train, {
                  startsAt: next.start,
                  endsAt: next.end,
                }),
              );
          }}
        />
        <Copy variant="small" tone="secondary">
          Timetable times, in Irish time.
        </Copy>
      </View>
      <View style={{ gap: 6 }}>
        <Copy variant="label" tone="secondary">
          Tell me from
        </Copy>
        <View style={wrap}>
          {[5, 10, 15].map((value) => (
            <Button
              key={value}
              label={`${value} min late`}
              selected={late === value}
              onPress={() => setLate(value)}
            />
          ))}
        </View>
      </View>
      {times &&
      insideQuietHours({ startsAt: times.start, endsAt: times.end }, quiet) ? (
        <Problem>
          {`This is all inside your quiet hours, ${quiet.quietStartsAt} to ${quiet.quietEndsAt}, so nothing would be sent.`}
        </Problem>
      ) : null}
      {problem ? <Problem>{problem}</Problem> : null}
      <View style={wrap}>
        <Button label="Save alert" primary busy={busy} onPress={save} />
        <Button label="Cancel" disabled={busy} onPress={onCancel} />
      </View>
    </View>
  );
}

function QuietHours({
  device,
  busy,
  onSave,
  onCancel,
}: {
  device: AlertDevice;
  busy: boolean;
  onSave: (start: string, end: string) => void;
  onCancel: () => void;
}) {
  const [window, setWindow] = useState<[string, string]>([
    device.quietStartsAt,
    device.quietEndsAt,
  ]);
  const [problem, setProblem] = useState<string>();
  return (
    <View style={{ gap: 10 }}>
      <Times
        labels={["Quiet from", "Until"]}
        values={window}
        onChange={(values) => {
          setProblem(undefined);
          setWindow(values);
        }}
      />
      {problem ? <Problem>{problem}</Problem> : null}
      <View style={wrap}>
        <Button
          label="Save quiet hours"
          primary
          busy={busy}
          onPress={() => {
            const times = readTimes(...window);
            if (times) onSave(times.start, times.end);
            else setProblem(badTimes);
          }}
        />
        <Button label="Cancel" disabled={busy} onPress={onCancel} />
      </View>
    </View>
  );
}

export function TripAlerts({
  trip,
  departure,
}: {
  trip: Trip;
  departure?: string;
}) {
  const api = useApi();
  const alerts = useAlerts();
  const [editing, setEditing] = useState<"alert" | "quiet">();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [allowed, setAllowed] = useState(true);

  useFocusEffect(
    useCallback(() => {
      let active = true;
      function check() {
        void loadAlerts(api);
        void pushAllowed().then((value) => {
          if (active) setAllowed(value);
        });
      }
      check();
      const subscription = AppState.addEventListener("change", (state) => {
        if (state === "active") check();
      });
      return () => {
        active = false;
        subscription.remove();
      };
    }, [api]),
  );

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(undefined);
    try {
      await action();
      setEditing(undefined);
    } catch (reason) {
      setError(alertError(reason));
    } finally {
      setBusy(false);
    }
  }

  if (alerts.kind === "hidden") return null;
  if (alerts.kind === "unavailable")
    return (
      <View style={{ gap: 4 }}>
        <Copy variant="section" accessibilityRole="header">
          Delay alerts
        </Copy>
        <Copy variant="small" tone="secondary">
          Not available in the app yet.
        </Copy>
      </View>
    );

  const turnOff = (
    <Button
      label="Turn off all alerts on this phone"
      busy={busy}
      onPress={() => void run(() => turnOffAlerts(api))}
    />
  );
  const failure = error ? <Problem>{error}</Problem> : null;

  if (alerts.kind === "paused")
    return (
      <View style={{ gap: 10 }}>
        <Notice title="Delay alerts are paused">
          Nobody is being sent alerts at the moment. Yours are still saved.
        </Notice>
        <View style={wrap}>{turnOff}</View>
        {failure}
      </View>
    );
  if (alerts.kind === "error")
    return (
      <Notice
        title="Could not check your delay alerts"
        retry={() => void loadAlerts(api, true)}
      >
        {alerts.message}
      </Notice>
    );

  const { device } = alerts;
  const route = alertRoute(trip);
  const alert = findAlert(device, route);
  const blocked = !allowed && (alert || error);

  async function save(settings: AlertSettings) {
    const granted = await askForPush();
    setAllowed(granted);
    if (!granted) throw new Error("Alerts need notifications to be on.");
    await saveAlert(api, route, settings);
  }

  return (
    <View style={{ gap: 10 }}>
      <Copy variant="section" accessibilityRole="header">
        Delay alerts
      </Copy>
      {alerts.forgotten && !device ? (
        <Notice title="Alerts on this phone had expired">
          Turn them on again below.
        </Notice>
      ) : null}
      {editing === "alert" ? (
        <Setup
          saved={alert}
          departure={departure}
          device={device}
          busy={busy}
          onSave={(settings) => void run(() => save(settings))}
          onCancel={() => setEditing(undefined)}
        />
      ) : alert ? (
        <>
          <Copy>
            {`${dayNames(alert.days)}, leaving ${alert.startsAt} to ${alert.endsAt}, from ${alert.minDelayMinutes} minutes late or cancelled.`}
          </Copy>
          <View style={wrap}>
            <Button
              label="Change"
              disabled={busy}
              onPress={() => setEditing("alert")}
            />
            <Button
              label="Turn off for this trip"
              busy={busy}
              onPress={() => void run(() => deleteAlert(api, alert.id))}
            />
          </View>
        </>
      ) : (
        <>
          <Copy variant="small" tone="secondary">
            Get a notification when this trip is late or cancelled.
          </Copy>
          <View style={wrap}>
            <Button
              label="Tell me about delays"
              onPress={() => {
                setError(undefined);
                setEditing("alert");
              }}
            />
          </View>
        </>
      )}
      {failure}
      {blocked ? (
        <Notice title="Notifications are off for Traein">
          Turn them on in your phone&apos;s settings to get alerts.
        </Notice>
      ) : null}
      {blocked ? (
        <View style={wrap}>
          <Button
            label="Open settings"
            onPress={() => void Linking.openSettings()}
          />
        </View>
      ) : null}
      {device && editing === "quiet" ? (
        <QuietHours
          device={device}
          busy={busy}
          onSave={(start, end) =>
            void run(() => setQuietHours(api, start, end))
          }
          onCancel={() => setEditing(undefined)}
        />
      ) : null}
      {device && !editing ? (
        <>
          <Copy variant="small" tone="secondary">
            {`Quiet hours ${device.quietStartsAt} to ${device.quietEndsAt}, for every trip on this phone.`}
          </Copy>
          <View style={wrap}>
            <Button
              label="Change quiet hours"
              disabled={busy}
              onPress={() => setEditing("quiet")}
            />
            {turnOff}
          </View>
        </>
      ) : null}
    </View>
  );
}
