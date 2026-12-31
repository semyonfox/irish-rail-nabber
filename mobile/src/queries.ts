export const STATIONS = `
  query Stations($stationType: String, $isDart: Boolean) {
    stations(stationType: $stationType, isDart: $isDart) {
      stationCode
      mainCode
      stationDesc
      stationType
      isDart
      latitude
      longitude
    }
  }
`;

export const STATION_BOARD = `
  query StationBoard($stationCode: String!, $limit: Int) {
    stationBoard(stationCode: $stationCode, limit: $limit) {
      trainCode
      trainDate
      origin
      destination
      trainType
      direction
      status
      scheduledArrival
      scheduledDeparture
      expectedArrival
      expectedDeparture
      lateMinutes
      dueIn
      lastLocation
    }
    railFeedStatus {
      endpoint
      lastSuccessAt
      stale
    }
  }
`;

const railTrip = (trouble: string) => `
  query RailTrip($from: String!, $to: String!, $arriveBy: String) {
    railTrip(from: $from, to: $to, arriveBy: $arriveBy) {
      from { code name }
      to { code name }
      hasTimetable
      timetableUpdatedAt
      liveUpdatedAt
      liveStale
      trains {
        trainCode
        trainDate
        origin
        destination
        state
        tracked
        scheduledDeparture
        expectedDeparture
        departureDelayMinutes
        scheduledArrival
        expectedArrival
        arrivalDelayMinutes
        lastLocation
        lastSeenAt
        arrivalRange {
          earliest
          likely
          latest
          runs
        }
        ${trouble}
        arriveBy {
          inTime
          runs
          basis
          chance
        }
        usual {
          runs
          since
          dayKind
          within5
          late6to10
          over10
          medianDelayMinutes
        }
      }
    }
  }
`;

export const RAIL_TRIP = railTrip(
  "trouble { fromName toName trains lostMinutes until }",
);
export const LEGACY_RAIL_TRIP = railTrip("");

export const TRAIN_JOURNEY = `
  query TrainJourney($trainCode: String!, $trainDate: String) {
    trainJourney(trainCode: $trainCode, trainDate: $trainDate) {
      locationCode
      locationFullName
      locationOrder
      trainOrigin
      trainDestination
      scheduledArrival
      scheduledDeparture
      expectedArrival
      expectedDeparture
      actualArrival
      actualDeparture
      stopType
    }
    railFeedStatus {
      endpoint
      lastSuccessAt
      stale
    }
  }
`;

const busTrip = (operatorFields: string) => `
  query BusTrip($fromStopId: String!, $toStopId: String!) {
    busTrip(fromStopId: $fromStopId, toStopId: $toStopId) {
      from { stopId name }
      to { stopId name }
      hasTimetable
      timetableUpdatedAt
      liveUpdatedAt
      liveStale
      buses {
        tripId
        serviceDate
        ${operatorFields}
        routeShortName
        headsign
        origin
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
`;

export const BUS_TRIP = busTrip("operatorName operatorHasLive");
export const LEGACY_BUS_TRIP = busTrip("");

export const BUS_TRIP_STOPS = `
  query BusTripStops($tripId: String!, $serviceDate: String!, $to: String) {
    busTripStops(tripId: $tripId, serviceDate: $serviceDate, to: $to) {
      tripId
      serviceDate
      routeShortName
      headsign
      operatorName
      operatorHasLive
      state
      lastSeenAt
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

export const BUS_STOPS = `
  query BusStops($search: String, $limit: Int) {
    busStops(search: $search, limit: $limit) {
      stopId
      stopCode
      stopName
      latitude
      longitude
    }
  }
`;

export const LIVE_TRAINS = `
  query LiveTrains {
    liveTrains {
      trainCode
      trainDate
      latitude
      longitude
      trainStatus
      direction
      trainType
      fetchedAt
    }
    countryBoard(limit: 200, minutes: 45, onePerTrain: true) {
      trainCode
      trainDate
      origin
      destination
      lateMinutes
    }
    railFeedStatus {
      endpoint
      lastSuccessAt
      stale
    }
  }
`;

export const BUS_VEHICLES = `
  query BusVehicles($limit: Int) {
    busRealtimeStatus {
      vehiclesLastSuccessAt
    }
    busVehicles(limit: $limit) {
      entityId
      vehicleId
      routeId
      routeShortName
      headsign
      operatorName
      latitude
      longitude
    }
  }
`;

export const BUS_STOP_BOARD = `
  query BusStopBoard($stopId: String!, $limit: Int) {
    busStopBoard(stopId: $stopId, limit: $limit) {
      entityId
      tripId
      routeId
      routeShortName
      routeLongName
      operatorName
      headsign
      serviceDate
      scheduledTime
      expectedTime
      delaySeconds
      scheduleRelationship
      fetchedAt
    }
  }
`;

export const ALERT_CONFIG = `
  query TripAlertConfig {
    result: tripAlertConfig {
      enabled
      androidPush
    }
  }
`;

export const SET_ALERT_ADDRESS = `
  mutation SetAlertAddress($token: String!, $endpoint: String!) {
    result: setAlertAddress(token: $token, endpoint: $endpoint)
  }
`;

export const REGISTER_ALERT_DEVICE = `
  mutation RegisterAlertDevice($input: AlertDeviceInput!) {
    result: registerAlertDevice(input: $input) {
      id
      token
    }
  }
`;

const tripAlert = `
  id
  mode
  from
  to
  days
  startsAt
  endsAt
  minDelayMinutes
`;

export const ALERT_DEVICE = `
  mutation AlertDevice($token: String!) {
    result: alertDevice(token: $token) {
      id
      quietStartsAt
      quietEndsAt
      alerts {
        ${tripAlert}
      }
    }
  }
`;

export const SAVE_TRIP_ALERT = `
  mutation SaveTripAlert($token: String!, $input: TripAlertInput!, $id: String) {
    result: saveTripAlert(token: $token, input: $input, id: $id) {
      ${tripAlert}
    }
  }
`;

export const DELETE_TRIP_ALERT = `
  mutation DeleteTripAlert($token: String!, $id: String!) {
    result: deleteTripAlert(token: $token, id: $id)
  }
`;

export const SET_ALERT_QUIET_HOURS = `
  mutation SetAlertQuietHours($token: String!, $startsAt: String!, $endsAt: String!) {
    result: setAlertQuietHours(token: $token, startsAt: $startsAt, endsAt: $endsAt)
  }
`;

export const DELETE_ALERT_DEVICE = `
  mutation DeleteAlertDevice($token: String!) {
    result: deleteAlertDevice(token: $token)
  }
`;
