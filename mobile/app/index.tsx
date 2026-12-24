import { useRouter } from "expo-router";
import { useEffect, useEffectEvent, useState } from "react";
import { View } from "react-native";

import { alertRoute, deleteTripAlerts, type AlertRoute } from "../src/alerts";
import type { BusStop } from "../src/api";
import { BusStopSearch, stopLabel } from "../src/bus-stops";
import { onAlertOpened } from "../src/notifications";
import type { SavedStation } from "../src/saved-stations";
import {
  loadSavedTrips,
  reverse,
  storeTrips,
  tripKey,
  type Trip,
} from "../src/saved-trips";
import { useApi } from "../src/session";
import { StationSearch, useStations } from "../src/station-search";
import { usePalette } from "../src/theme";
import { returnDirection } from "../src/trip";
import { TripBoard } from "../src/trip-board";
import {
  Button,
  Card,
  Copy,
  Notice,
  Row,
  Screen,
  Skeleton,
  useBack,
} from "../src/ui";

function Back({ onBack }: { onBack: () => void }) {
  useBack(onBack);
  return <Button label="Back" onPress={onBack} />;
}

function endpoints(trip: Trip) {
  return trip.mode === "bus"
    ? [stopLabel(trip.from), stopLabel(trip.to)]
    : [trip.from.stationDesc, trip.to.stationDesc];
}

type Picking =
  { mode: "rail"; from?: SavedStation } | { mode: "bus"; from?: BusStop };

function Picker({
  initialMode,
  saved,
  onPick,
  onBack,
}: {
  initialMode?: Trip["mode"];
  saved: Trip[];
  onPick: (trip: Trip) => void;
  onBack?: () => void;
}) {
  const [pick, setPick] = useState<Picking>({ mode: initialMode ?? "rail" });
  const [search, setSearch] = useState("");
  const bus = pick.mode === "bus";
  const list = useStations(!bus);
  const from = bus ? pick.from && stopLabel(pick.from) : pick.from?.stationDesc;
  function start(mode: Picking["mode"]) {
    setPick({ mode });
    setSearch("");
  }
  const back = from ? () => start(pick.mode) : onBack;
  const field = { label: from ? "To" : "From", search, setSearch };
  return (
    <Screen
      key={from ?? "start"}
      title="My trip"
      refresh={bus ? undefined : list.refresh}
      refreshing={!bus && list.refreshing}
    >
      <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
        <Copy variant="section" accessibilityRole="header" style={{ flex: 1 }}>
          {from ? `From ${from}` : "Where are you travelling from?"}
        </Copy>
        {back ? <Back onBack={back} /> : null}
      </View>
      {!from && !search && saved.length ? (
        <View style={{ gap: 8 }}>
          <Copy variant="label" tone="brand">
            Saved trips
          </Copy>
          <Card>
            {saved.map((trip, index) => (
              <Row
                key={tripKey(trip)}
                first={index === 0}
                onPress={() => onPick(trip)}
              >
                <Copy variant="label" style={{ flex: 1 }}>
                  {trip.mode === "bus" ? "Bus · " : ""}
                  {endpoints(trip).join(" to ")}
                </Copy>
              </Row>
            ))}
          </Card>
        </View>
      ) : null}
      {!from ? (
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
          <Button label="Train" selected={!bus} onPress={() => start("rail")} />
          <Button label="Bus" selected={bus} onPress={() => start("bus")} />
        </View>
      ) : null}
      {bus ? (
        <BusStopSearch
          {...field}
          exclude={pick.from?.stopId}
          onSelect={(stop) => {
            if (pick.from) onPick({ mode: "bus", from: pick.from, to: stop });
            else {
              setPick({ mode: "bus", from: stop });
              setSearch("");
            }
          }}
        />
      ) : (
        <StationSearch
          {...field}
          list={list}
          exclude={pick.from?.stationCode}
          onSelect={(station) => {
            if (pick.from) onPick({ from: pick.from, to: station });
            else {
              setPick({ mode: "rail", from: station });
              setSearch("");
            }
          }}
        />
      )}
    </Screen>
  );
}

function Direction({
  trip,
  onSwap,
  saving,
}: {
  trip: Trip;
  onSwap?: () => void;
  saving: boolean;
}) {
  const colours = usePalette();
  const names = endpoints(trip);
  const colour = trip.mode === "bus" ? colours.busDeep : colours.brand;
  const dot = {
    width: 10,
    height: 10,
    borderRadius: 5,
    borderColor: colour,
    borderWidth: 2,
  };
  return (
    <View style={{ flexDirection: "row", gap: 12, alignItems: "center" }}>
      <View
        style={{ flex: 1, gap: 8 }}
        accessible
        accessibilityLabel={`From ${names.join(" to ")}`}
      >
        {names.map((name, index) => (
          <View
            key={index}
            style={{ flexDirection: "row", gap: 10, alignItems: "flex-start" }}
          >
            {index === 0 ? (
              <View
                style={{
                  position: "absolute",
                  left: 4,
                  width: 2,
                  top: 13,
                  bottom: -21,
                  backgroundColor: colour,
                }}
              />
            ) : null}
            <View
              style={[
                dot,
                {
                  marginTop: 8,
                  backgroundColor: index === 0 ? colours.paper : colour,
                },
              ]}
            />
            <Copy variant="section" style={{ flex: 1 }}>
              {name}
            </Copy>
          </View>
        ))}
      </View>
      {onSwap ? (
        <Button
          label="Swap stations"
          icon="swap"
          disabled={saving}
          onPress={onSwap}
        />
      ) : null}
    </View>
  );
}

function isReturn(original: Trip, current: Trip) {
  return (
    original.mode !== "bus" &&
    current.mode !== "bus" &&
    original.from.stationCode !== current.from.stationCode
  );
}

type SavedTrip = { original: Trip; current: Trip };

export default function MyTrip() {
  const [saved, setSaved] = useState<SavedTrip[]>();
  const [active, setActive] = useState<Trip>();
  const [picking, setPicking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  // a tapped alert opens the trip afresh, even over another service's stops
  const [visit, setVisit] = useState(0);
  const api = useApi();
  const router = useRouter();

  const openAlert = useEffectEvent((route: AlertRoute) => {
    for (const { original } of saved ?? []) {
      const directions =
        original.mode === "bus" ? [original] : [original, reverse(original)];
      const trip = directions.find((item) => {
        const { mode, from, to } = alertRoute(item);
        return mode === route.mode && from === route.from && to === route.to;
      });
      if (!trip) continue;
      router.navigate("/");
      setVisit((count) => count + 1);
      select(trip);
      return;
    }
  });
  const loaded = !!saved;
  useEffect(
    () => (loaded ? onAlertOpened((route) => openAlert(route)) : undefined),
    [loaded],
  );

  useEffect(() => {
    void loadSavedTrips().then((trips) => {
      const returning = returnDirection(Date.now());
      const initial = trips.map((original) => ({
        original,
        current:
          returning && original.mode !== "bus" ? reverse(original) : original,
      }));
      setActive(initial[0]?.current);
      setSaved(initial);
    });
  }, []);

  function select(route: Trip) {
    const original = saved?.find(
      (item) => tripKey(item.original) === tripKey(route),
    )?.original;
    const trip =
      original && original.mode !== "bus" && isReturn(original, route)
        ? reverse(original)
        : (original ?? route);
    setError(undefined);
    setSaved((entries) =>
      entries?.map((entry) =>
        tripKey(entry.original) === tripKey(trip)
          ? { ...entry, current: trip }
          : entry,
      ),
    );
    setActive(trip);
    setPicking(false);
  }

  if (!saved)
    return (
      <Screen title="My trip">
        <Skeleton label="Loading saved trips" />
      </Screen>
    );

  if (!active || picking)
    return (
      <Picker
        initialMode={active?.mode}
        saved={saved.map(({ current }) => current)}
        onPick={select}
        onBack={active ? () => setPicking(false) : undefined}
      />
    );

  const key = tripKey(active);
  const entry = saved.find(({ original }) => tripKey(original) === key);
  const reversed = entry && isReturn(entry.original, active);

  async function save(next: SavedTrip[], updated?: Trip, removed?: Trip) {
    setSaving(true);
    try {
      if (removed) await deleteTripAlerts(api, removed);
    } catch {
      setError("Its delay alerts could not be turned off, so it was kept.");
      setSaving(false);
      return;
    }
    try {
      await storeTrips(next.map(({ original }) => original));
      setSaved(next);
      if (updated) setActive(updated);
      setError(undefined);
    } catch {
      setError("Try again in a moment.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <TripBoard
      key={`${key}:${visit}`}
      trip={active}
      saved={!!entry}
      saving={saving}
      onTime={(arriveBy) => {
        if (active.mode === "bus") return;
        const current = { ...active, arriveBy };
        if (!entry) {
          setActive(current);
          return;
        }
        const original = reversed ? reverse(current) : current;
        void save(
          saved.map((item) => (item === entry ? { original, current } : item)),
          current,
        );
      }}
      direction={
        <View style={{ gap: 4 }}>
          <Direction
            trip={active}
            saving={saving}
            onSwap={
              active.mode === "bus" ? undefined : () => select(reverse(active))
            }
          />
          {active.mode === "bus" ? (
            !entry && (
              <Copy variant="small" tone="secondary">
                Save each direction separately.
              </Copy>
            )
          ) : (
            <Copy variant="small" tone={entry ? "brand" : "secondary"}>
              {entry
                ? reversed
                  ? "Return direction"
                  : "Saved direction"
                : "Save this trip to see the return journey from 13:00."}
            </Copy>
          )}
        </View>
      }
    >
      <View style={{ gap: 8 }}>
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
          <Button
            label="Change trip"
            disabled={saving}
            onPress={() => setPicking(true)}
          />
          <Button
            label={entry ? "Remove trip" : "Save trip"}
            primary={!entry}
            busy={saving}
            onPress={() =>
              void (entry
                ? save(
                    saved.filter((item) => item !== entry),
                    undefined,
                    entry.original,
                  )
                : save([{ original: active, current: active }, ...saved]))
            }
          />
        </View>
        {error ? (
          <Notice title="Could not update saved trips" darken>
            {error}
          </Notice>
        ) : null}
      </View>
    </TripBoard>
  );
}
