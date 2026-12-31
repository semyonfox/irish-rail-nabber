import { useEffect, useState, type ComponentProps, type SubmitEvent } from "react";
import { useClient } from "urql";
import type { AlertDevice } from "../graphql/alerts";
import {
  dayNames,
  daySummary,
  defaultSettings,
  insideQuietHours,
  suggestedDays,
  type AlertSettings,
} from "../utils/alertSettings";
import {
  alertError,
  deleteAlert,
  expiredMessage,
  findAlert,
  loadAlerts,
  saveAlert,
  setQuietHours,
  turnOffAlerts,
  useAlerts,
  type AlertRoute,
} from "../utils/alerts";
import { Card } from "./ui";

const blockedMessage =
  "Notifications are blocked. Allow them for Traein in your browser’s site settings.";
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

function QuietButton(props: ComponentProps<"button">) {
  return <button type="button" className="btn btn-quiet" {...props} />;
}

function FormButtons({
  save,
  blocked,
  busy,
  onCancel,
}: {
  save: string;
  blocked: boolean;
  busy: boolean;
  onCancel: () => void;
}) {
  return (
    <div className="flex flex-wrap gap-2">
      <button type="submit" className="btn btn-primary" disabled={blocked}>
        {save}
      </button>
      <QuietButton disabled={busy} onClick={onCancel}>
        Cancel
      </QuietButton>
    </div>
  );
}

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
  const [settings, setSettings] = useState(saved ?? defaultSettings(departure));
  const [train, setTrain] = useState(saved ? undefined : departure);
  const { days, startsAt, endsAt, minDelayMinutes } = settings;
  const quiet = device ?? defaultQuiet;
  const problem = !days.length
    ? "Choose at least one day."
    : startsAt === endsAt
      ? "Choose two different times."
      : null;
  const silent = startsAt && endsAt && !problem && insideQuietHours(settings, quiet);
  function setTimes(startsAt: string, endsAt: string) {
    const times = { startsAt, endsAt };
    const follow = train && startsAt && endsAt;
    setSettings({ ...settings, ...times, days: follow ? suggestedDays(train, times) : days });
  }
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
              <QuietButton
                key={name}
                aria-pressed={selected}
                onClick={() => {
                  setTrain(undefined);
                  setSettings({
                    ...settings,
                    days: selected
                      ? days.filter((item) => item !== day)
                      : [...days, day].sort((a, b) => a - b),
                  });
                }}
              >
                {name}
              </QuietButton>
            );
          })}
        </div>
      </fieldset>
      <div className="grid gap-1">
        <div className="flex flex-wrap gap-3">
          <TimeField
            label="Leaving from"
            value={startsAt}
            onChange={(startsAt) => setTimes(startsAt, endsAt)}
          />
          <TimeField
            label="Until"
            value={endsAt}
            onChange={(endsAt) => setTimes(startsAt, endsAt)}
          />
        </div>
        <p className="text-xs text-muted">Timetable times, in Irish time.</p>
      </div>
      <fieldset>
        <legend className="mb-1 text-sm font-semibold">Tell me from</legend>
        <div className="flex flex-wrap gap-2">
          {[5, 10, 15].map((value) => (
            <QuietButton
              key={value}
              aria-pressed={minDelayMinutes === value}
              onClick={() => setSettings({ ...settings, minDelayMinutes: value })}
            >
              {value} min late
            </QuietButton>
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
      <FormButtons
        save="Save alert"
        blocked={busy || Boolean(problem)}
        busy={busy}
        onCancel={onCancel}
      />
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
      <FormButtons
        save="Save quiet hours"
        blocked={busy || start === end}
        busy={busy}
        onCancel={onCancel}
      />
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
    if ((await Notification.requestPermission()) !== "granted") throw new Error(blockedMessage);
    await saveAlert(client, route, settings);
  }

  if (alerts.kind === "hidden") return null;
  const failure = error && (
    <p className="tone-block px-3 py-2" data-tone="bad" role="alert">
      {error}
    </p>
  );
  const turnOff = (
    <QuietButton disabled={busy} onClick={() => void run(() => turnOffAlerts(client))}>
      Turn off all alerts in this browser
    </QuietButton>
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
          <QuietButton onClick={() => void loadAlerts(client, true)}>Try again</QuietButton>
        </div>
      </>
    );
  } else {
    const { device, forgotten } = alerts;
    const alert = findAlert(device, route);
    content = (
      <>
        {forgotten && !device && <p role="status">{expiredMessage}</p>}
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
            <p>
              <strong>Delay alerts on.</strong> {daySummary(alert.days)}, leaving {alert.startsAt}{" "}
              to {alert.endsAt}, from {alert.minDelayMinutes} minutes late or cancelled.
            </p>
            {Notification.permission !== "granted" && (
              <p className="tone-block px-3 py-2" data-tone="warn" role="status">
                {blockedMessage}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <QuietButton disabled={busy} onClick={() => setEditing("alert")}>
                Change
              </QuietButton>
              <QuietButton
                disabled={busy}
                onClick={() => void run(() => deleteAlert(client, alert.id))}
              >
                Turn off for this trip
              </QuietButton>
            </div>
          </>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-ink-2">Get a notification when this trip is late or cancelled.</p>
            <QuietButton
              onClick={() => {
                setError(undefined);
                setEditing("alert");
              }}
            >
              Tell me about delays
            </QuietButton>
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
              <QuietButton disabled={busy} onClick={() => setEditing("quiet")}>
                Change quiet hours
              </QuietButton>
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
