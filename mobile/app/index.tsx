import { useFocusEffect, useRouter } from "expo-router";
import { useCallback, useMemo, useState } from "react";
import { View } from "react-native";

import { alertRoute } from "../src/alerts";
import { clock, type LiveTrain } from "../src/api";
import {
  wholeNetwork,
  type MapPoint,
  type MapStation,
  type MapTarget,
} from "../src/map-data";
import { MapScreen } from "../src/map-screen";
import { positionOf, railRoute } from "../src/rail-route";
import { useSavedStations, type SavedStation } from "../src/saved-stations";
import {
  loadSavedTrips,
  reverse,
  tripKey,
  type Trip,
} from "../src/saved-trips";
import { useApi } from "../src/session";
import { Sheet } from "../src/sheet";
import {
  StationBoard,
  useStationBoard,
  type BoardTrain,
} from "../src/station-board";
import { useStations } from "../src/station-search";
import { StopList } from "../src/stop-list";
import {
  JourneyNotices,
  TrainSummary,
  useTrainJourney,
} from "../src/train-journey";
import { trainName, TrainSearch } from "../src/train-search";
import { returnDirection } from "../src/trip";
import { Button, useBack } from "../src/ui";
import { useResource } from "../src/use-resource";

const trainId = (train: { trainCode: string; trainDate: string | null }) =>
  `${train.trainCode}:${train.trainDate ?? ""}`;

function useTripShortcuts() {
  const [trips, setTrips] = useState<Trip[]>([]);
  useFocusEffect(
    useCallback(() => {
      let current = true;
      void loadSavedTrips().then((saved) => {
        const returning = returnDirection(Date.now());
        if (current)
          setTrips(
            saved.map((trip) =>
              returning && trip.mode !== "bus" ? reverse(trip) : trip,
            ),
          );
      });
      return () => {
        current = false;
      };
    }, []),
  );
  return trips;
}

const tripName = (trip: Trip) =>
  trip.mode === "bus"
    ? `${trip.from.stopName ?? "Bus"} to ${trip.to.stopName ?? trip.to.stopId}`
    : `${trip.from.stationDesc} to ${trip.to.stationDesc}`;

export default function TrainMap() {
  const router = useRouter();
  const api = useApi();
  const live = useResource(api.trains, { interval: 45_000 });
  const stations = useStations();
  const savedStations = useSavedStations();
  const trips = useTripShortcuts();
  const [searching, setSearching] = useState(false);
  const [search, setSearch] = useState("");
  const [station, setStation] = useState<SavedStation>();
  const [train, setTrain] = useState<Omit<BoardTrain, "cancelled">>();
  const [cancelled, setCancelled] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [target, setTarget] = useState<MapTarget>(wholeNetwork);

  const records = live.data?.trains;
  const points = useMemo(
    () =>
      (records ?? []).flatMap<MapPoint>((item) => {
        const position = positionOf(item);
        if (!position) return [];
        return {
          id: trainId(item),
          longitude: position[0],
          latitude: position[1],
          label: `${trainName(item)}, train ${item.trainCode}`,
          caption: item.destination ? `to ${item.destination}` : undefined,
        };
      }),
    [records],
  );
  const places = useMemo(
    () =>
      (stations.data ?? []).flatMap<MapStation>((item) => {
        const position = positionOf(item);
        return position
          ? { id: item.stationCode, name: item.stationDesc, position }
          : [];
      }),
    [stations.data],
  );

  const board = useStationBoard(station);
  const journey = useTrainJourney(train && { ...train, cancelled });
  // the poll brings a new list every minute, and the route only depends on this
  const calling = journey.stops.map(({ locationCode }) => locationCode).join();
  const route = useMemo(() => {
    const byCode = new Map(places.map(({ id, position }) => [id, position]));
    const stops = calling.split(",").flatMap((code) => {
      const position = byCode.get(code);
      return position ? [position] : [];
    });
    return stops.length > 1 ? { lines: railRoute(stops), stops } : undefined;
  }, [calling, places]);

  const point = train && points.find(({ id }) => id === trainId(train));

  const openTrain = useCallback(
    (next: Omit<BoardTrain, "cancelled">, isCancelled = false) => {
      setTrain(next);
      setCancelled(isCancelled);
      setExpanded(false);
      setSearching(false);
      const found = records?.find((item) => trainId(item) === trainId(next));
      const position = found && positionOf(found);
      if (position) setTarget({ positions: [position], zoom: 9 });
    },
    [records],
  );
  const openStation = useCallback(
    (next: SavedStation) => {
      setStation(next);
      setTrain(undefined);
      setExpanded(false);
      setSearching(false);
      const place = places.find(({ id }) => id === next.stationCode);
      if (place) setTarget({ positions: [place.position], zoom: 11 });
    },
    [places],
  );
  const pickTrain = useCallback(
    (id: string) => {
      const found = records?.find((item) => trainId(item) === id);
      if (!found) return;
      setStation(undefined);
      openTrain(found);
    },
    [records, openTrain],
  );
  const pickStation = useCallback(
    (id: string) => {
      const place = places.find((item) => item.id === id);
      if (place) openStation({ stationCode: id, stationDesc: place.name });
    },
    [places, openStation],
  );
  function closeTrain() {
    setTrain(undefined);
    setExpanded(false);
    const place = places.find(({ id }) => id === station?.stationCode);
    if (place) setTarget({ positions: [place.position], zoom: 11 });
  }
  function close() {
    setTrain(undefined);
    setStation(undefined);
    setExpanded(false);
  }

  useBack(
    searching
      ? () => setSearching(false)
      : expanded
        ? () => setExpanded(false)
        : train
          ? closeTrain
          : station
            ? close
            : undefined,
  );

  const updated = clock(
    records?.reduce<string | null>(
      (latest, { fetchedAt }) =>
        fetchedAt && (!latest || fetchedAt > latest) ? fetchedAt : latest,
      null,
    ) ?? null,
  );
  const late = live.data?.delays.filter((delay) => delay > 5).length ?? 0;
  const ends = journey.stops[0];
  const name =
    train &&
    trainName({
      trainCode: train.trainCode,
      origin: ends?.trainOrigin || train.origin,
      destination: ends?.trainDestination || train.destination,
    });

  const trainSheet = train ? (
    <Sheet
      key={trainId(train)}
      title={name ?? ""}
      detail={[
        name !== `Train ${train.trainCode}` && `Train ${train.trainCode}`,
        records && !point && "No position reported",
        point &&
          (live.error || live.data?.stale) &&
          `Last position ${updated ?? "out of date"}`,
      ]
        .filter(Boolean)
        .join(" · ")}
      back={
        station && {
          label: `Back to ${station.stationDesc}`,
          onPress: closeTrain,
        }
      }
      expanded={expanded}
      onExpand={journey.stops.length ? setExpanded : undefined}
      onClose={close}
    >
      <TrainSummary journey={journey} station={station?.stationCode} />
      <JourneyNotices journey={journey} />
      {journey.stops.length ? (
        <View style={{ alignItems: "flex-start" }}>
          <Button
            label={expanded ? "Hide stops" : "All stops"}
            onPress={() => setExpanded(!expanded)}
          />
        </View>
      ) : null}
      {expanded ? (
        <StopList
          {...journey.list}
          from={station?.stationCode}
          stale={journey.stale}
        />
      ) : null}
    </Sheet>
  ) : null;
  const stationSheet = station ? (
    <Sheet
      key={station.stationCode}
      title={station.stationDesc}
      detail="Pick your train to see how late it is"
      expanded={expanded}
      onExpand={setExpanded}
      onClose={close}
    >
      <StationBoard
        key={station.stationCode}
        station={station}
        board={board}
        onTrain={(next) => openTrain(next, next.cancelled)}
      />
    </Sheet>
  ) : null;

  return (
    <View style={{ flex: 1 }}>
      {/* the search covers the map, so a screen reader shouldn't reach it */}
      <View style={{ flex: 1 }} aria-hidden={searching}>
        <MapScreen
          map={{
            points,
            mode: "rail",
            selected: point,
            onSelect: pickTrain,
            stations: places,
            selectedStation: station?.stationCode,
            onStation: pickStation,
            route,
            target,
          }}
          search={{
            label: "Find your train",
            hint: "Station, route or train code",
            onPress: () => setSearching(true),
          }}
          shortcuts={[
            ...trips.map((trip) => ({
              key: tripKey(trip),
              label: tripName(trip),
              icon: "trip" as const,
              onPress: () =>
                router.navigate({
                  pathname: "/trip",
                  params: { ...alertRoute(trip), visit: `${Date.now()}` },
                }),
            })),
            ...savedStations.map((item) => ({
              key: item.stationCode,
              label: item.stationDesc,
              icon: "train" as const,
              onPress: () => openStation(item),
            })),
          ]}
          status={
            live.kind === "loading"
              ? "Loading trains…"
              : points.length
                ? `${points.length} trains${updated ? ` at ${updated}` : ""}`
                : "No train positions reported"
          }
          problem={
            live.error
              ? {
                  title: records
                    ? `Showing trains from ${updated ?? "earlier"}`
                    : "Trains unavailable",
                  detail: live.error,
                }
              : live.data?.stale
                ? {
                    title: `Positions stopped updating${updated ? ` at ${updated}` : ""}`,
                    detail: "The Irish Rail position feed has gone quiet.",
                  }
                : undefined
          }
          onRefresh={live.refresh}
          refreshing={live.refreshing}
          reframe={
            point
              ? {
                  label: "Centre on this train",
                  onPress: () =>
                    setTarget({
                      positions: [[point.longitude, point.latitude]],
                      zoom: 9,
                    }),
                }
              : {
                  label: "Show the whole network",
                  onPress: () => setTarget({ ...wholeNetwork }),
                }
          }
          sheet={trainSheet ?? stationSheet}
          tall={expanded}
        />
      </View>
      {searching ? (
        <TrainSearch
          search={search}
          setSearch={setSearch}
          trains={records}
          trainsError={live.error}
          onRetry={() => void live.refresh()}
          stations={stations}
          saved={savedStations}
          onTrain={(next: LiveTrain) => {
            setStation(undefined);
            openTrain(next);
          }}
          onStation={openStation}
          onClose={() => setSearching(false)}
          footer={
            live.data
              ? `${late} more than 5 min late on boards for the next 45 minutes.`
              : undefined
          }
        />
      ) : null}
    </View>
  );
}
