import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import type { CombinedError } from "urql";
import { stopPath, type Mode } from "../utils/paths";
import { savedParams, type SavedTrip } from "../utils/savedTrips";
import type { Trip } from "../utils/trip";
import TripPicker, { type Station } from "./TripPicker";
import { Icon, Segmented } from "./ui";

type Choice = { code: string; label: string };
type Choices = Partial<Record<keyof Trip, Choice>>;

export default function DepartureFinder({
  initialMode,
  stations,
  error,
  retry,
  saved,
}: {
  initialMode: Mode;
  stations: Station[] | undefined;
  error: CombinedError | undefined;
  retry: () => void;
  saved: SavedTrip[];
}) {
  const navigate = useNavigate();
  const showButton = useRef<HTMLButtonElement>(null);
  const [mode, setMode] = useState(initialMode);
  const [drafts, setDrafts] = useState<Record<Mode, Choices>>({ rail: {}, bus: {} });
  const [field, setField] = useState<keyof Trip | null>(null);
  const bus = mode === "bus";
  const choices = drafts[mode];
  const { from, to } = choices;
  const trip = { from: from?.code ?? "", to: to?.code ?? "" };

  function update(next: Choices) {
    setDrafts({ ...drafts, [mode]: next });
  }

  function showDepartures() {
    if (!from) {
      setField("from");
      return;
    }
    const path = to ? `/trip?${savedParams({ ...trip, mode }, saved)}` : stopPath(mode, from.code);
    void navigate(path);
  }

  return (
    <section className="departure-finder" aria-label="Find departures">
      <div className="departure-heading">
        <h2>Departures</h2>
        <Segmented<Mode>
          label="Travel by"
          options={[
            { value: "rail", label: "Train" },
            { value: "bus", label: "Bus" },
          ]}
          value={mode}
          onChange={(next) => {
            setField(null);
            setMode(next);
          }}
        />
      </div>
      <div className="departure-fields">
        {(["from", "to"] as const).map((item) => (
          <div className="departure-field" key={item}>
            <TripPicker
              key={mode}
              field={item}
              bus={bus}
              trip={trip}
              shown={
                choices[item]?.label ??
                (item === "to" ? "Anywhere (optional)" : bus ? "Choose a stop" : "Choose a station")
              }
              saved={saved}
              stations={stations}
              error={error}
              retry={retry}
              open={field === item}
              onOpenChange={(open) => setField(open ? item : null)}
              choose={({ code, name, meta }) => {
                const label = bus ? `${name} (${meta})` : name;
                update({ ...choices, [item]: { code, label } });
                if (item === "to" && !from) setField("from");
              }}
            />
            {item === "to" && to && (
              <button
                type="button"
                className="icon-btn"
                aria-label="Clear destination"
                title="Clear destination"
                onClick={() => {
                  update({ from });
                  showButton.current?.focus();
                }}
              >
                <Icon name="x" />
              </button>
            )}
          </div>
        ))}
      </div>
      <div className="departure-actions">
        {!bus && from && to && (
          <button
            type="button"
            className="icon-btn"
            aria-label="Swap stations"
            title="Swap stations"
            onClick={() => update({ from: to, to: from })}
          >
            <Icon name="swap" />
          </button>
        )}
        <button ref={showButton} type="button" className="btn btn-brand" onClick={showDepartures}>
          {to ? (bus ? "Show direct buses" : "Show direct trains") : "Show departures"}
        </button>
      </div>
    </section>
  );
}
