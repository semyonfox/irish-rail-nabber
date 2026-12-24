import { useEffect, useState, type SubmitEvent } from "react";
import { useClient } from "urql";
import type { AlertDevice } from "../graphql/alerts";
import {
  dayNames,
  daySummary,
  defaultSettings,
  insideQuietHours,
  type AlertSettings,
} from "../utils/alertSettings";
import {
  alertError,
  deleteAlert,
  findAlert,
  loadAlerts,
  saveAlert,
  setQuietHours,
  turnOffAlerts,
  useAlerts,
  type AlertRoute,
} from "../utils/alerts";
import { Card } from "./ui";

const defaultQuiet = { quietStartsAt: "22:00", quietEndsAt: "07:00" };

function TimeField({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="grid gap-1 text-sm font-semibold">
      {label}
      <input
        type="time"
        required
        className="control"
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
    </label>
  );
}

function Setup({
  initial,
  device,
  busy,
  onSave,
  onCancel,
}: {
  initial: AlertSettings;
  device?: AlertDevice;
  busy: boolean;
  onSave: (settings: AlertSettings) => void;
  onCancel: () => void;
}) {
  const [settings, setSettings] = useState(initial);
  const { days, startsAt, endsAt, minDelayMinutes } = settings;
  const quiet = device ?? defaultQuiet;
  const problem = !days.length
    ? "Choose at least one day."
    : startsAt === endsAt
      ? "Choose two different times."
      : null;
  const silent = startsAt && endsAt && !problem && insideQuietHours(settings, quiet);
  return (
    <form
      className="grid gap-4"
      onSubmit={(event: SubmitEvent) => {
        event.preventDefault();
        if (!problem) onSave(settings);
      }}
    >
      <fieldset className="grid gap-1">
        <legend className="mb-1 text-sm font-semibold">Days</legend>
        <div className="flex flex-wrap gap-2">
          {dayNames.map((name, index) => {
            const day = index + 1;
            const selected = days.includes(day);
            return (
              <button
                key={name}
                type="button"
                className="btn btn-quiet"
                aria-pressed={selected}
                onClick={() =>
                  setSettings({
                    ...settings,
                    days: selected
                      ? days.filter((item) => item !== day)
                      : [...days, day].sort((a, b) => a - b),
                  })
                }
              >
                {name}
              </button>
            );
          })}
        </div>
      </fieldset>
      <div className="grid gap-1">
        <div className="flex flex-wrap gap-3">
          <TimeField
            label="Leaving from"
            value={startsAt}
            onChange={(startsAt) => setSettings({ ...settings, startsAt })}
          />
          <TimeField
            label="Until"
            value={endsAt}
            onChange={(endsAt) => setSettings({ ...settings, endsAt })}
          />
        </div>
        <p className="text-xs text-muted">Timetable times, in Irish time.</p>
      </div>
      <fieldset>
        <legend className="mb-1 text-sm font-semibold">Tell me from</legend>
        <div className="flex flex-wrap gap-2">
          {[5, 10, 15].map((value) => (
            <button
              key={value}
              type="button"
              className="btn btn-quiet"
              aria-pressed={minDelayMinutes === value}
              onClick={() => setSettings({ ...settings, minDelayMinutes: value })}
            >
              {value} min late
            </button>
          ))}
        </div>
      </fieldset>
      {problem && <p role="status">{problem}</p>}
      {silent && (
        <p className="tone-block px-3 py-2" data-tone="warn" role="status">
          This is all inside your quiet hours, {quiet.quietStartsAt} to {quiet.quietEndsAt}, so
          nothing would be sent.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn btn-primary" disabled={busy || Boolean(problem)}>
          Save alert
        </button>
        <button type="button" className="btn btn-quiet" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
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
  const [start, setStart] = useState(device.quietStartsAt);
  const [end, setEnd] = useState(device.quietEndsAt);
  return (
    <form
      className="grid gap-3"
      onSubmit={(event: SubmitEvent) => {
        event.preventDefault();
        if (start !== end) onSave(start, end);
      }}
    >
      <div className="flex flex-wrap gap-3">
        <TimeField label="Quiet from" value={start} onChange={setStart} />
        <TimeField label="Until" value={end} onChange={setEnd} />
      </div>
      {start === end && <p role="status">Choose two different times.</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn btn-primary" disabled={busy || start === end}>
          Save quiet hours
        </button>
        <button type="button" className="btn btn-quiet" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export default function TripAlerts({
  route,
  departure,
}: {
  route: AlertRoute;
  departure?: string;
}) {
  const client = useClient();
  const alerts = useAlerts();
  const [editing, setEditing] = useState<"alert" | "quiet">();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  useEffect(() => void loadAlerts(client), [client]);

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

  async function save(settings: AlertSettings) {
    if ((await Notification.requestPermission()) !== "granted")
      throw new Error(
        "Notifications are blocked. Allow them for Traein in your browser’s site settings.",
      );
    await saveAlert(client, route, settings);
  }

  if (alerts.kind === "hidden") return null;
  const failure = error && (
    <p className="tone-block px-3 py-2" data-tone="bad" role="alert">
      {error}
    </p>
  );
  const turnOff = (
    <button
      type="button"
      className="btn btn-quiet"
      disabled={busy}
      onClick={() => void run(() => turnOffAlerts(client))}
    >
      Turn off all alerts in this browser
    </button>
  );

  let content;
  if (alerts.kind === "paused") {
    content = (
      <>
        <p>
          Delay alerts are paused. Nobody is being sent alerts at the moment. Yours are still saved.
        </p>
        <div>{turnOff}</div>
      </>
    );
  } else if (alerts.kind === "error") {
    content = (
      <>
        <p role="status">Couldn’t check your delay alerts. {alerts.message}</p>
        <div>
          <button
            type="button"
            className="btn btn-quiet"
            onClick={() => void loadAlerts(client, true)}
          >
            Try again
          </button>
        </div>
      </>
    );
  } else {
    const { device, forgotten } = alerts;
    const alert = findAlert(device, route);
    content = (
      <>
        {forgotten && !device && (
          <p role="status">Alerts in this browser had expired. Turn them on again.</p>
        )}
        {editing === "alert" ? (
          <Setup
            initial={alert ?? defaultSettings(departure)}
            device={device}
            busy={busy}
            onSave={(settings) => void run(() => save(settings))}
            onCancel={() => setEditing(undefined)}
          />
        ) : alert ? (
          <>
            <p>
              <strong>Delay alerts on.</strong> {daySummary(alert.days)}, leaving {alert.startsAt}{" "}
              to {alert.endsAt}, from {alert.minDelayMinutes} minutes late or cancelled.
            </p>
            {Notification.permission !== "granted" && (
              <p className="tone-block px-3 py-2" data-tone="warn" role="status">
                Notifications are blocked. Allow them for Traein in your browser’s site settings.
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="btn btn-quiet"
                disabled={busy}
                onClick={() => setEditing("alert")}
              >
                Change
              </button>
              <button
                type="button"
                className="btn btn-quiet"
                disabled={busy}
                onClick={() => void run(() => deleteAlert(client, alert.id))}
              >
                Turn off for this trip
              </button>
            </div>
          </>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-ink-2">Get a notification when this trip is late or cancelled.</p>
            <button
              type="button"
              className="btn btn-quiet"
              onClick={() => {
                setError(undefined);
                setEditing("alert");
              }}
            >
              Tell me about delays
            </button>
          </div>
        )}
        {device && editing === "quiet" && (
          <QuietHours
            device={device}
            busy={busy}
            onSave={(start, end) => void run(() => setQuietHours(client, start, end))}
            onCancel={() => setEditing(undefined)}
          />
        )}
        {device && !editing && (
          <div className="grid gap-2 border-t border-line pt-3">
            <p className="text-muted">
              Quiet hours {device.quietStartsAt} to {device.quietEndsAt}, for every trip in this
              browser.
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="btn btn-quiet"
                disabled={busy}
                onClick={() => setEditing("quiet")}
              >
                Change quiet hours
              </button>
              {turnOff}
            </div>
          </div>
        )}
      </>
    );
  }
  return (
    <Card className="grid gap-3 p-4 text-sm">
      {content}
      {failure}
    </Card>
  );
}
