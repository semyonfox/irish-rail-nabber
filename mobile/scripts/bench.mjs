import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { performance } from "node:perf_hooks";
import { fileURLToPath, pathToFileURL } from "node:url";

registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (error) {
      if (
        (specifier.startsWith("./") || specifier.startsWith("../")) &&
        context.parentURL
      ) {
        const candidate = new URL(`${specifier}.ts`, context.parentURL);
        if (existsSync(fileURLToPath(candidate))) {
          return { shortCircuit: true, url: candidate.href };
        }
      }
      throw error;
    }
  },
});

const apiUrl = pathToFileURL(
  fileURLToPath(new URL("../src/api.ts", import.meta.url)),
).href;
const mapDataUrl = pathToFileURL(
  fileURLToPath(new URL("../src/map-data.ts", import.meta.url)),
).href;
const searchUrl = pathToFileURL(
  fileURLToPath(new URL("../src/station-search.ts", import.meta.url)),
).href;

const { createApi } = await import(apiUrl);
const { ireland, mapGroups } = await import(mapDataUrl);
const { filterStations, indexStations } = await import(searchUrl);

function makeStations(count) {
  const prefixes = [
    "Dublin",
    "Cork",
    "Galway",
    "Limerick",
    "Bray",
    "Drogheda",
    "Dundalk",
    "Maynooth",
    "Greystones",
    "Malahide",
    "Howth",
    "Sligo",
    "Wexford",
    "Waterford",
    "Athlone",
    "Kilkenny",
  ];
  return Array.from({ length: count }, (_, i) => ({
    stationCode: `ST${String(i).padStart(3, "0")}`,
    stationDesc: `${prefixes[i % prefixes.length]} Junction ${i + 1}`,
  }));
}

function makeTrains(count) {
  return Array.from({ length: count }, (_, i) => ({
    trainCode: `A${100 + i}`,
    trainDate: "11 Dec 2026",
    latitude: 51.8 + ((i * 37) % 300) / 100,
    longitude: -9.8 + ((i * 53) % 380) / 100,
    trainStatus: i % 5 === 0 ? "N" : "R",
    direction: i % 2 === 0 ? "Northbound" : "Southbound",
    trainType: i % 3 === 0 ? "DART" : "InterCity",
  }));
}

function makeBusVehicles(count) {
  return Array.from({ length: count }, (_, i) => {
    const cluster = i < 200;
    const coincident = i < 30;
    const lat = coincident
      ? 53.3498
      : cluster
        ? 53.346 + ((i * 19) % 70) / 10000
        : 51.6 + ((i * 73) % 360) / 100;
    const lng = coincident
      ? -6.2603
      : cluster
        ? -6.265 + ((i * 29) % 90) / 10000
        : -9.9 + ((i * 97) % 390) / 100;
    return {
      entityId: `ent-${i}`,
      vehicleId: `veh-${i}`,
      routeId: `rt-${i % 120}`,
      routeShortName: String((i % 120) + 1),
      headsign: `Terminus ${i % 40}`,
      operatorName: i % 4 === 0 ? "Go-Ahead Ireland" : "Dublin Bus",
      latitude: lat,
      longitude: lng,
    };
  });
}

function makeStationBoard(count) {
  return Array.from({ length: count }, (_, i) => {
    const hour = String(8 + Math.floor(i / 6)).padStart(2, "0");
    const min = String((i * 10) % 60).padStart(2, "0");
    return {
      trainCode: `E${200 + i}`,
      origin: "Bray",
      destination: "Malahide",
      trainType: "DART",
      status: i % 17 === 0 ? "Cancelled" : "En Route",
      scheduledArrival: `${hour}:${min}:00`,
      scheduledDeparture: `${hour}:${min}:00`,
      expectedArrival: `${hour}:${min}:00`,
      expectedDeparture: `${hour}:${min}:00`,
      lateMinutes: i % 5,
    };
  });
}

function makeBusBoard(count) {
  const base = Date.UTC(2026, 11, 11, 10, 0, 0);
  return Array.from({ length: count }, (_, i) => {
    const scheduled = new Date(base + i * 180_000).toISOString();
    const expected = new Date(base + i * 180_000 + (i % 4) * 60_000).toISOString();
    return {
      entityId: `dep-${i}`,
      tripId: `trip-${i}`,
      routeId: `rt-${i % 10}`,
      routeShortName: String(39 + (i % 10)),
      routeLongName: "Ongar to UCD Belfield",
      operatorName: "Dublin Bus",
      headsign: "UCD Belfield",
      serviceDate: "20261211",
      scheduledTime: scheduled,
      expectedTime: expected,
      delaySeconds: i % 3 === 0 ? null : (i % 4) * 60,
      scheduleRelationship: "SCHEDULED",
      fetchedAt: new Date(base - 30_000).toISOString(),
    };
  });
}

const fixtures = {
  stations: makeStations(171),
  trains: makeTrains(75),
  feeds: [
    {
      endpoint: "getCurrentTrainsXML",
      lastSuccessAt: "2026-12-11T10:00:00Z",
      stale: false,
    },
    {
      endpoint: "getStationDataByCodeXML",
      lastSuccessAt: "2026-12-11T10:00:00Z",
      stale: false,
    },
  ],
  busVehicles: makeBusVehicles(2000),
  stationBoard: makeStationBoard(60),
  busBoard: makeBusBoard(30),
};

const responses = {
  Stations: { data: { stations: fixtures.stations } },
  LiveTrains: {
    data: { liveTrains: fixtures.trains, railFeedStatus: fixtures.feeds },
  },
  BusVehicles: {
    data: {
      busRealtimeStatus: { vehiclesLastSuccessAt: "2026-12-11T10:00:00Z" },
      busVehicles: fixtures.busVehicles,
    },
  },
  StationBoard: {
    data: {
      stationBoard: fixtures.stationBoard,
      railFeedStatus: fixtures.feeds,
    },
  },
  BusStopBoard: { data: { busStopBoard: fixtures.busBoard } },
};

let currentPayload = responses.Stations;
globalThis.fetch = async () => ({
  ok: true,
  status: 200,
  headers: new Headers(),
  json: async () => currentPayload,
});

const api = createApi(async () => null);
const signal = new AbortController().signal;

const busPoints = fixtures.busVehicles.map((v) => ({
  id: v.entityId,
  latitude: v.latitude,
  longitude: v.longitude,
  label: v.routeShortName,
  detail: `${v.headsign} · ${v.operatorName}`,
}));

const trainPoints = fixtures.trains.map((t) => ({
  id: `${t.trainCode}:${t.trainDate}`,
  latitude: t.latitude,
  longitude: t.longitude,
  label: `Train ${t.trainCode}`,
  detail: `${t.trainType} · ${t.trainStatus} · ${t.direction}`,
}));

const dublinZoom = {
  latitude: 53.3498,
  longitude: -6.2603,
  latitudeDelta: 0.008,
  longitudeDelta: 0.01,
};

async function bench(name, iterations, fn) {
  for (let i = 0; i < Math.min(20, Math.ceil(iterations / 10)); i += 1) {
    await fn();
  }
  const start = performance.now();
  for (let i = 0; i < iterations; i += 1) {
    await fn();
  }
  const totalMs = performance.now() - start;
  const perOpMs = totalMs / iterations;
  console.log(
    `${name.padEnd(42)} ${perOpMs.toFixed(4).padStart(9)} ms/op  (${iterations} iters, ${totalMs.toFixed(1)} ms)`,
  );
}

await bench("api.stations (171 stations)", 400, () => {
  currentPayload = responses.Stations;
  return api.stations(signal);
});

await bench("api.trains (75 trains + feeds)", 400, () => {
  currentPayload = responses.LiveTrains;
  return api.trains(signal);
});

await bench("api.busPositions (2000 vehicles)", 60, () => {
  currentPayload = responses.BusVehicles;
  return api.busPositions(signal);
});

await bench("api.stationBoard (60 events + feeds)", 400, () => {
  currentPayload = responses.StationBoard;
  return api.stationBoard("CNLLY", signal);
});

await bench("api.busBoard (30 departures)", 400, () => {
  currentPayload = responses.BusStopBoard;
  return api.busBoard("8220DB000001", signal);
});

await bench("mapGroups(2000 buses, ireland)", 400, () =>
  mapGroups(busPoints, ireland),
);

await bench("mapGroups(2000 buses, dublin zoom)", 400, () =>
  mapGroups(busPoints, dublinZoom),
);

await bench("mapGroups(75 trains, ireland)", 2000, () =>
  mapGroups(trainPoints, ireland),
);

const searchQueries = ["", "d", "du", "dub", "dubl", "dublin"];
const indexedStations = indexStations(fixtures.stations);

await bench("station search indexed (6 queries x 171)", 2000, () => {
  let total = 0;
  for (const query of searchQueries) {
    const needle = query.trim().toLocaleLowerCase("en-IE");
    total += filterStations(indexedStations, needle).length;
  }
  return total;
});

await bench("indexStations (171 stations, once)", 400, () =>
  indexStations(fixtures.stations),
);
