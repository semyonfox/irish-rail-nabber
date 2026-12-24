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
  arriveBy: { inTime: number; runs: number; basis: "USUAL" | "LIVE" } | null;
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
