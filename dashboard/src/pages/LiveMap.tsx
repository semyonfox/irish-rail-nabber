import LiveMapShell from "../components/LiveMapShell";
import { lazy, Suspense, useState } from "react";
import type { MapRouteSelection, MapStationSelection } from "../components/TrainMap";
import NetworkStats from "../components/NetworkStats";
import TrainDetail from "../components/TrainDetail";
import StationDetail from "../components/StationDetail";
import RouteDetail from "../components/RouteDetail";
import { STATIONS } from "../graphql/queries";
import { busUpdateAge as feedUpdateAge } from "../utils/busRealtime";
import { useLiveRail } from "../utils/useLiveRail";
import { usePollingQuery } from "../utils/usePollingQuery";
import type { RailStation } from "../components/TrainMap";
import RequestError from "../components/RequestError";
import Picker from "../components/Picker";

const TrainMap = lazy(() => import("../components/TrainMap"));

interface StationsData {
  stations: (RailStation & { mainCode: string })[];
}

const feedLabels = new Map([
  ["getAllStationsXML", "Station list"],
  ["getCurrentTrainsXML", "Train positions"],
  ["getHaconTrainsXML", "Train details"],
  ["getStationDataByCodeXML", "Station boards"],
  ["getTrainMovementsXML", "Train movements"],
]);

export default function LiveMap() {
  const [selectedTrain, setSelectedTrain] = useState<{
    trainCode: string;
    trainDate: string | null;
  } | null>(null);
  const [selectedStation, setSelectedStation] = useState<RailStation | null>(null);
  const [selectedRoute, setSelectedRoute] = useState<MapRouteSelection | null>(null);

  const [{ data: liveData, error: liveError }, retryLive] = useLiveRail();
  const [{ data: stationsData, error: stationsError }, retryStations] =
    usePollingQuery<StationsData>({ query: STATIONS });

  const trains = liveData?.liveTrains ?? [];
  const stations = stationsData?.stations ?? [];
  const board = liveData?.countryBoard ?? [];
  const feedStatus = liveData?.railFeedStatus;
  const staleFeeds = feedStatus?.filter((feed) => feed.stale) ?? [];
  const hasStaleFeed = staleFeeds.length > 0;
  const status = liveError
    ? "Updates unavailable"
    : !liveData
      ? "Checking rail feed"
      : hasStaleFeed
        ? "Stale rail data"
        : feedStatus
          ? "Latest rail feed"
          : "Rail freshness unavailable";

  const selectTrain = (trainCode: string) => {
    const trainDate = trains.find((train) => train.trainCode === trainCode)?.trainDate ?? null;
    setSelectedTrain({ trainCode, trainDate });
    setSelectedStation(null);
    setSelectedRoute(null);
  };

  const selectStation = (station: MapStationSelection) => {
    setSelectedStation(station);
    setSelectedTrain(null);
    setSelectedRoute(null);
  };

  const selectRoute = (route: MapRouteSelection) => {
    setSelectedRoute(route);
    setSelectedTrain(null);
    setSelectedStation(null);
  };

  const hasSheet = Boolean(selectedTrain || selectedStation || selectedRoute);
  const trainOptions = trains
    .map((train) => ({
      value: train.trainCode,
      label: train.direction || train.trainType || "Route unavailable",
      meta:
        train.latitude == null || train.longitude == null
          ? `${train.trainCode}, no position`
          : train.trainCode,
      group: "Trains",
    }))
    .sort((left, right) => left.label.localeCompare(right.label));
  const stationOptions = stations
    .filter((station) => station.stationCode === station.mainCode)
    .map(({ stationCode, stationDesc }) => ({
      value: stationCode,
      label: stationDesc,
      meta: stationCode,
      group: "Stations",
    }));

  return (
    <LiveMapShell
      title="Live rail services"
      hasSheet={hasSheet}
      map={
        <Suspense
          fallback={
            <div
              className="train-map relative h-full w-full"
              role="status"
              aria-label="Loading the rail map"
            />
          }
        >
          <TrainMap
            trains={trains}
            stations={stations}
            selectedTrainCode={selectedTrain?.trainCode}
            selectedTrainDate={selectedTrain?.trainDate}
            selectedStationCode={selectedStation?.stationCode}
            onTrainClick={selectTrain}
            onStationClick={selectStation}
            onRouteClick={selectRoute}
          />
        </Suspense>
      }
      summary={
        <NetworkStats
          trains={trains}
          stations={stations}
          board={board}
          known={Boolean(liveData)}
          stationsKnown={Boolean(stationsData)}
          live={Boolean(feedStatus) && !hasStaleFeed && !liveError}
          status={status}
          statusTone={hasStaleFeed ? "warn" : undefined}
          find={
            <Picker
              label="Find a train or station"
              className="control picker-trigger mt-3 w-full"
              value={selectedTrain?.trainCode ?? selectedStation?.stationCode ?? ""}
              options={
                !liveData && !stationsData ? undefined : [...trainOptions, ...stationOptions]
              }
              placeholder="Find a train or station"
              emptyText="No trains or stations match. Try another name or code."
              onChange={({ value, group }) => {
                const station = stations.find((item) => item.stationCode === value);
                if (group === "Trains") selectTrain(value);
                else if (station) {
                  setSelectedStation(station);
                  setSelectedTrain(null);
                  setSelectedRoute(null);
                }
              }}
            />
          }
        >
          {hasStaleFeed && (
            <ul className="mt-3 space-y-1 text-sm text-warn" aria-label="Stale rail feeds">
              {staleFeeds.map(({ endpoint, lastSuccessAt }) => (
                <li key={endpoint}>
                  {feedLabels.get(endpoint) ?? endpoint} ·{" "}
                  {lastSuccessAt ? (
                    <time dateTime={lastSuccessAt}>{feedUpdateAge(lastSuccessAt)}</time>
                  ) : (
                    feedUpdateAge(null)
                  )}
                </li>
              ))}
            </ul>
          )}
          <p className="mt-3 text-sm text-ink-2">
            Choose a train or station, or click one on the map. No account needed.
          </p>
          {liveError ? (
            <RequestError
              bare
              error={liveError}
              title={liveData ? "Showing last loaded rail data" : "Rail data unavailable"}
              onRetry={() => retryLive({ requestPolicy: "network-only" })}
            />
          ) : null}
          {stationsError ? (
            <RequestError
              bare
              error={stationsError}
              title="Stations unavailable"
              onRetry={() => retryStations({ requestPolicy: "network-only" })}
            />
          ) : null}
          {liveData && trains.length === 0 && !liveError ? (
            <p className="mt-3 text-sm text-muted" role="status">
              {staleFeeds.some((feed) => feed.endpoint === "getCurrentTrainsXML")
                ? "Train positions may be out of date."
                : "No trains in the latest rail feed."}
            </p>
          ) : null}
        </NetworkStats>
      }
    >
      {selectedTrain && (
        <TrainDetail
          key={`${selectedTrain.trainCode}-${selectedTrain.trainDate}`}
          trainCode={selectedTrain.trainCode}
          trainDate={selectedTrain.trainDate}
          onClose={() => setSelectedTrain(null)}
        />
      )}
      {selectedStation && (
        <StationDetail
          key={selectedStation.stationCode}
          station={selectedStation}
          onClose={() => setSelectedStation(null)}
        />
      )}
      {selectedRoute && (
        <RouteDetail route={selectedRoute} onClose={() => setSelectedRoute(null)} />
      )}
    </LiveMapShell>
  );
}
