//! apply input limits here so direct GraphQL callers get the same protection
//! as callers using the chat wrapper
//! ADR-0003

pub(crate) fn clamp_i32(value: i32, min: i32, max: i32) -> i32 {
    debug_assert!(min <= max);
    value.clamp(min, max)
}

pub(crate) const STATION_BOARD_LIMIT: (i32, i32) = (1, 200);
pub(crate) const TRAIN_HISTORY_HOURS: (i32, i32) = (1, 168);
pub(crate) const ANALYTICS_HOURS: (i32, i32) = (1, 168);
/// `stationDelayStats.limit`: 1 through 200, above the 171 stations Irish Rail lists,
/// so the station table can search every station rather than the 100 most delayed
pub(crate) const STATION_DELAY_STATS_LIMIT: (i32, i32) = (1, 200);
pub(crate) const ROUTE_RELIABILITY_HOURS: (i32, i32) = (1, 720);
pub(crate) const ROUTE_RELIABILITY_MIN_TRAINS: (i32, i32) = (1, 20);
