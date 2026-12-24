import { useEffect, useState } from "react";
import { View } from "react-native";

import type { SavedStation } from "../src/saved-stations";
import {
  loadSavedTrips,
  reverse,
  storeTrips,
  tripKey,
  type Trip,
} from "../src/saved-trips";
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

function Picker({
  saved,
  onPick,
  onBack,
}: {
  saved: Trip[];
  onPick: (trip: Trip) => void;
  onBack?: () => void;
}) {
  const list = useStations();
  const [from, setFrom] = useState<SavedStation>();
  const [search, setSearch] = useState("");
  const back = from
    ? () => {
        setFrom(undefined);
        setSearch("");
      }
    : onBack;
  return (
    <Screen
      key={from?.stationCode ?? "start"}
      title="My trip"
      refresh={list.refresh}
      refreshing={list.refreshing}
    >
      <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
        <Copy variant="section" accessibilityRole="header" style={{ flex: 1 }}>
          {from ? `From ${from.stationDesc}` : "Where are you travelling from?"}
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
                  {trip.from.stationDesc} to {trip.to.stationDesc}
                </Copy>
              </Row>
            ))}
          </Card>
        </View>
      ) : null}
      <StationSearch
        label={from ? "To" : "From"}
        list={list}
        exclude={from?.stationCode}
        search={search}
        setSearch={setSearch}
        onSelect={(station) => {
          if (from) onPick({ from, to: station });
          else {
            setFrom(station);
            setSearch("");
          }
        }}
      />
    </Screen>
  );
}

function Direction({
  trip,
  onSwap,
  saving,
}: {
  trip: Trip;
  onSwap: () => void;
  saving: boolean;
}) {
  const colours = usePalette();
  const dot = {
    width: 10,
    height: 10,
    borderRadius: 5,
    borderColor: colours.brand,
    borderWidth: 2,
  };
  return (
    <View style={{ flexDirection: "row", gap: 12, alignItems: "center" }}>
      <View
        style={{ flex: 1, gap: 8 }}
        accessible
        accessibilityLabel={`From ${trip.from.stationDesc} to ${trip.to.stationDesc}`}
      >
        {[trip.from, trip.to].map((station, index) => (
          <View
            key={station.stationCode}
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
                  backgroundColor: colours.brand,
                }}
              />
            ) : null}
            <View
              style={[
                dot,
                {
                  marginTop: 8,
                  backgroundColor: index === 0 ? colours.paper : colours.brand,
                },
              ]}
            />
            <Copy variant="section" style={{ flex: 1 }}>
              {station.stationDesc}
            </Copy>
          </View>
        ))}
      </View>
      <Button
        label="Swap stations"
        icon="swap"
        disabled={saving}
        onPress={onSwap}
      />
    </View>
  );
}

type SavedTrip = { original: Trip; current: Trip };

export default function MyTrip() {
  const [saved, setSaved] = useState<SavedTrip[]>();
  const [active, setActive] = useState<Trip>();
  const [picking, setPicking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    void loadSavedTrips().then((trips) => {
      const returning = returnDirection(Date.now());
      const initial = trips.map((original) => ({
        original,
        current: returning ? reverse(original) : original,
      }));
      setActive(initial[0]?.current);
      setSaved(initial);
    });
  }, []);

  if (!saved)
    return (
      <Screen title="My trip">
        <Skeleton label="Loading saved trips" />
      </Screen>
    );

  function select(route: Trip) {
    const original = saved?.find(
      (item) => tripKey(item.original) === tripKey(route),
    )?.original;
    const trip =
      original && original.from.stationCode !== route.from.stationCode
        ? reverse(original)
        : (original ?? route);
    setError(false);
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

  if (!active || picking)
    return (
      <Picker
        saved={saved.map(({ current }) => current)}
        onPick={select}
        onBack={active ? () => setPicking(false) : undefined}
      />
    );

  const key = tripKey(active);
  const entry = saved.find(({ original }) => tripKey(original) === key);
  const reversed =
    entry && entry.original.from.stationCode !== active.from.stationCode;

  async function save(next: SavedTrip[], updated?: Trip) {
    setSaving(true);
    try {
      await storeTrips(next.map(({ original }) => original));
      setSaved(next);
      if (updated) setActive(updated);
      setError(false);
    } catch {
      setError(true);
    } finally {
      setSaving(false);
    }
  }

  return (
    <TripBoard
      key={key}
      trip={active}
      saving={saving}
      onTime={(arriveBy) => {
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
            onSwap={() => select(reverse(active))}
          />
          <Copy variant="small" tone={entry ? "brand" : "secondary"}>
            {entry
              ? reversed
                ? "Return direction"
                : "Saved direction"
              : "Save this trip to see the return journey from 13:00."}
          </Copy>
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
              void save(
                entry
                  ? saved.filter((item) => item !== entry)
                  : [{ original: active, current: active }, ...saved],
              )
            }
          />
        </View>
        {error ? (
          <Notice title="Could not update saved trips" darken>
            Try again in a moment.
          </Notice>
        ) : null}
      </View>
    </TripBoard>
  );
}
