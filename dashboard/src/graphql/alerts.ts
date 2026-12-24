import { gql } from "urql";

export interface TripAlert {
  id: string;
  mode: "RAIL" | "BUS";
  from: string;
  to: string;
  days: number[];
  startsAt: string;
  endsAt: string;
  minDelayMinutes: number;
}

export interface AlertDevice {
  id: string;
  quietStartsAt: string;
  quietEndsAt: string;
  alerts: TripAlert[];
}

export const ALERT_CONFIG = gql<{
  result: { enabled: boolean; webPushPublicKey: string | null };
}>`
  query TripAlertConfig {
    result: tripAlertConfig {
      enabled
      webPushPublicKey
    }
  }
`;

export const REGISTER_ALERT_DEVICE = gql<{ result: { id: string; token: string } }>`
  mutation RegisterAlertDevice($input: AlertDeviceInput!) {
    result: registerAlertDevice(input: $input) {
      id
      token
    }
  }
`;

export const ALERT_DEVICE = gql<{ result: AlertDevice }>`
  mutation AlertDevice($token: String!) {
    result: alertDevice(token: $token) {
      id
      quietStartsAt
      quietEndsAt
      alerts {
        id
        mode
        from
        to
        days
        startsAt
        endsAt
        minDelayMinutes
      }
    }
  }
`;

export const SAVE_TRIP_ALERT = gql<{ result: TripAlert }>`
  mutation SaveTripAlert($token: String!, $input: TripAlertInput!, $id: String) {
    result: saveTripAlert(token: $token, input: $input, id: $id) {
      id
      mode
      from
      to
      days
      startsAt
      endsAt
      minDelayMinutes
    }
  }
`;

export const DELETE_TRIP_ALERT = gql<{ result: boolean }>`
  mutation DeleteTripAlert($token: String!, $id: String!) {
    result: deleteTripAlert(token: $token, id: $id)
  }
`;

export const SET_ALERT_QUIET_HOURS = gql<{ result: boolean }>`
  mutation SetAlertQuietHours($token: String!, $startsAt: String!, $endsAt: String!) {
    result: setAlertQuietHours(token: $token, startsAt: $startsAt, endsAt: $endsAt)
  }
`;

export const DELETE_ALERT_DEVICE = gql<{ result: boolean }>`
  mutation DeleteAlertDevice($token: String!) {
    result: deleteAlertDevice(token: $token)
  }
`;
