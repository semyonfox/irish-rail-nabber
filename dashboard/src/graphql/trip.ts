import { gql } from "urql";

export const RAIL_TRIP = gql`
  query RailTrip($from: String!, $to: String!, $arriveBy: String) {
    railTrip(from: $from, to: $to, arriveBy: $arriveBy) {
      from {
        code
        name
      }
      to {
        code
        name
      }
      hasTimetable
      liveUpdatedAt
      liveStale
      trains {
        trainCode
        trainDate
        state
        tracked
        scheduledDeparture
        expectedDeparture
        departureDelayMinutes
        scheduledArrival
        expectedArrival
        arrivalDelayMinutes
        arrivalRange {
          earliest
          latest
          runs
        }
        arriveBy {
          inTime
          runs
          basis
          chance
        }
        trouble {
          fromName
          toName
          trains
          lostMinutes
          until
        }
        lastLocation
        lastSeenAt
        usual {
          runs
          dayKind
          over10
        }
      }
    }
  }
`;

export interface TripTrain {
  trainCode: string;
  trainDate: string;
  state: "SCHEDULED" | "LIVE" | "DEPARTED" | "ARRIVED" | "CANCELLED";
  tracked: boolean;
  scheduledDeparture: string;
  expectedDeparture: string | null;
  departureDelayMinutes: number | null;
  scheduledArrival: string;
  expectedArrival: string | null;
  arrivalDelayMinutes: number | null;
  arrivalRange: { earliest: string; latest: string; runs: number } | null;
  arriveBy: {
    inTime: number;
    runs: number;
    basis: "USUAL" | "LIVE";
    chance: "VERY_LIKELY" | "PROBABLE" | "EITHER_WAY" | "UNLIKELY";
  } | null;
  trouble: {
    fromName: string;
    toName: string;
    trains: number;
    lostMinutes: number;
    until: string;
  } | null;
  lastLocation: string | null;
  lastSeenAt: string | null;
  usual: {
    runs: number;
    dayKind: "WEEKDAY" | "SATURDAY" | "SUNDAY";
    over10: number;
  } | null;
}

export interface RailTrip {
  from: { code: string; name: string };
  to: { code: string; name: string };
  hasTimetable: boolean;
  liveUpdatedAt: string | null;
  liveStale: boolean;
  trains: TripTrain[];
}

export const BUS_TRIP = gql`
  query BusTrip($from: String!, $to: String!) {
    busTrip(fromStopId: $from, toStopId: $to) {
      from {
        code: stopId
        name
      }
      to {
        code: stopId
        name
      }
      liveUpdatedAt
      liveStale
      hasTimetable
      buses {
        tripId
        serviceDate
        routeShortName
        operatorName
        operatorHasLive
        headsign
        destination
        state
        scheduledDeparture
        expectedDeparture
        departureDelayMinutes
        departureSource(position: true)
        scheduledArrival
        expectedArrival
        arrivalDelayMinutes
        arrivalSource(position: true)
        lastSeenAt
        tracked
      }
      changes {
        off {
          code: stopId
          name
        }
        on {
          code: stopId
          name
        }
        walkingMetres
        changeSeconds
        spareSeconds
        timetableState
        state
        reason
        first {
          tripId
          serviceDate
          routeShortName
          operatorName
          operatorHasLive
          headsign
          destination
          state
          scheduledDeparture
          expectedDeparture
          departureDelayMinutes
          departureSource(position: true)
          scheduledArrival
          expectedArrival
          arrivalDelayMinutes
          arrivalSource(position: true)
          lastSeenAt
          tracked
        }
        second {
          tripId
          serviceDate
          routeShortName
          operatorName
          operatorHasLive
          headsign
          destination
          state
          scheduledDeparture
          expectedDeparture
          departureDelayMinutes
          departureSource(position: true)
          scheduledArrival
          expectedArrival
          arrivalDelayMinutes
          arrivalSource(position: true)
          lastSeenAt
          tracked
        }
      }
    }
  }
`;

type BusTimeSource = "REPORTED" | "CARRIED_FORWARD" | "POSITION" | "NONE";

export interface TripBus {
  tripId: string;
  serviceDate: string;
  routeShortName: string | null;
  headsign: string | null;
  destination: string | null;
  operatorName: string | null;
  operatorHasLive: boolean;
  state: "LIVE" | "CANCELLED" | "SCHEDULED";
  scheduledDeparture: string;
  expectedDeparture: string | null;
  departureDelayMinutes: number | null;
  departureSource: BusTimeSource;
  scheduledArrival: string;
  expectedArrival: string | null;
  arrivalDelayMinutes: number | null;
  arrivalSource: BusTimeSource;
  lastSeenAt: string | null;
  tracked: boolean;
}

export interface BusTrip {
  from: { code: string; name: string };
  to: { code: string; name: string };
  liveUpdatedAt: string | null;
  liveStale: boolean;
  hasTimetable: boolean;
  buses: TripBus[];
  changes: BusConnection[];
}

export const BUS_TRIP_STOPS = gql`
  query BusTripStops($tripId: String!, $serviceDate: String!, $to: String) {
    busTripStops(tripId: $tripId, serviceDate: $serviceDate, to: $to) {
      routeShortName
      headsign
      operatorName
      operatorHasLive
      state
      liveStale
      stops {
        sequence
        stopId
        name
        scheduled
        expected
        delayMinutes
        source(position: true)
        skipped
        changeMinutes
      }
    }
  }
`;

export interface BusTripStop {
  sequence: number;
  stopId: string;
  name: string;
  scheduled: string;
  expected: string | null;
  delayMinutes: number | null;
  source: BusTimeSource;
  skipped: boolean;
  changeMinutes: number | null;
}

export type BusTripStops = Pick<
  TripBus,
  "routeShortName" | "headsign" | "operatorName" | "operatorHasLive" | "state"
> & {
  liveStale: boolean;
  stops: BusTripStop[];
};

export interface BusConnection {
  first: TripBus;
  second: TripBus;
  off: { code: string; name: string };
  on: { code: string; name: string };
  walkingMetres: number;
  changeSeconds: number;
  spareSeconds: number;
  timetableState: "FINE" | "TIGHT";
  state: "FINE" | "TIGHT" | "MISSED" | "NOT_KNOWN";
  reason: string;
}
