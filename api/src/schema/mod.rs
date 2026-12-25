pub mod analytics;
pub(crate) mod bounds;
pub mod bus;
pub mod bus_history;
pub mod bus_live;
pub mod bus_places;
pub mod bus_published;
pub(crate) mod bus_stop_search;
mod bus_trip;
mod insights;
pub(crate) mod rail_freshness;
pub(crate) mod rail_trip;
mod sql;
pub mod station;
pub mod train;
mod trip_alerts;
pub mod types;

use async_graphql::{MergedObject, Schema};
use sqlx::PgPool;

use crate::state::QueryCache;
use analytics::AnalyticsQuery;
use bus::BusQuery;
use bus_history::BusHistoryQuery;
use bus_live::BusLiveQuery;
use bus_places::BusPlacesQuery;
use bus_published::BusPublishedQuery;
pub(crate) use bus_trip::position::PositionCache;
use bus_trip::BusTripQuery;
use insights::InsightsQuery;
use rail_trip::RailTripQuery;
use station::StationQuery;
use train::TrainQuery;
pub(crate) use trip_alerts::redact_alert_error;
use trip_alerts::{TripAlertMutation, TripAlertQuery};

// ADR-0003
pub(crate) fn rail_cutoff(window: chrono::Duration) -> chrono::NaiveDateTime {
    chrono::Utc::now().naive_utc() - window
}

const MAX_QUERY_COMPLEXITY: usize = 1_000;
const MAX_QUERY_DEPTH: usize = 12;

#[derive(MergedObject, Default)]
pub struct Query(
    StationQuery,
    TrainQuery,
    RailTripQuery,
    AnalyticsQuery,
    BusQuery,
    BusHistoryQuery,
    BusLiveQuery,
    BusPlacesQuery,
    BusPublishedQuery,
    BusTripQuery,
    InsightsQuery,
    TripAlertQuery,
);

pub type AppSchema = Schema<Query, TripAlertMutation, async_graphql::EmptySubscription>;

pub fn build_schema(pool: PgPool, cache: QueryCache) -> AppSchema {
    bus_trip::position::warn_if_expiring(chrono::Utc::now().date_naive());
    Schema::build(
        Query::default(),
        TripAlertMutation,
        async_graphql::EmptySubscription,
    )
    .limit_complexity(MAX_QUERY_COMPLEXITY)
    .limit_depth(MAX_QUERY_DEPTH)
    .data(trip_alerts::TripAlertConfig::default())
    .data(pool)
    .data(cache)
    .finish()
}
