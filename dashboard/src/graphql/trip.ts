import { gql } from "urql";

export const RAIL_TRIP = gql`
  query RailTrip($from: String!, $to: String!) {
    railTrip(from: $from, to: $to) {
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
