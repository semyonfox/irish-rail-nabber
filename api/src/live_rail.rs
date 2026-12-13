use std::{convert::Infallible, sync::Arc, time::Duration};

use async_graphql::futures_util::stream;
use axum::{
    http::{header, StatusCode},
    response::{
        sse::{Event, KeepAlive, Sse},
        IntoResponse, Response,
    },
    Extension,
};
use serde::Serialize;
use sqlx::PgPool;
use tokio::{
    sync::{watch, Notify, Semaphore},
    time::{self, MissedTickBehavior},
};

use crate::schema::{
    rail_freshness::{rail_feed_status, RailFeedStatus},
    station::fetch_country_board_late_minutes,
    train::fetch_live_trains,
    types::TrainPosition,
};
use crate::state::QueryCache;

const REFRESH_INTERVAL: Duration = Duration::from_secs(15);
const DEFAULT_MAX_CONNECTIONS: usize = 256;

#[derive(Clone)]
pub struct LiveRail {
    updates: Arc<watch::Sender<Option<Arc<str>>>>,
    subscribed: Arc<Notify>,
    connections: Arc<Semaphore>,
}

impl LiveRail {
    pub fn spawn(pool: PgPool, cache: QueryCache) -> Self {
        let max_connections = std::env::var("LIVE_RAIL_MAX_CONNECTIONS")
            .ok()
            .and_then(|value| value.parse::<usize>().ok())
            .filter(|&value| value <= Semaphore::MAX_PERMITS)
            .unwrap_or(DEFAULT_MAX_CONNECTIONS);
        let (updates, _) = watch::channel(None);
        let rail = Self {
            updates: Arc::new(updates),
            subscribed: Arc::new(Notify::new()),
            connections: Arc::new(Semaphore::new(max_connections)),
        };
        tokio::spawn(produce(
            pool,
            cache,
            rail.updates.clone(),
            rail.subscribed.clone(),
        ));
        rail
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct LiveRailPayload<'a> {
    live_trains: Vec<TrainPosition>,
    country_board: Vec<LiveBoardEvent>,
    rail_feed_status: Option<&'a [RailFeedStatus]>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct LiveBoardEvent {
    late_minutes: Option<i32>,
}

async fn produce(
    pool: PgPool,
    cache: QueryCache,
    updates: Arc<watch::Sender<Option<Arc<str>>>>,
    subscribed: Arc<Notify>,
) {
    let mut interval = time::interval(REFRESH_INTERVAL);
    interval.set_missed_tick_behavior(MissedTickBehavior::Delay);
    loop {
        while updates.receiver_count() == 0 {
            subscribed.notified().await;
        }
        // the payload was cleared while idle, so fetch now rather than make
        // the new viewer wait out the rest of the old tick
        interval.reset_immediately();

        tokio::select! {
            biased;
            _ = updates.closed() => {}
            _ = async {
                loop {
                    interval.tick().await;
                    if updates.receiver_count() == 0 {
                        break;
                    }
                    match fetch_payload(&pool, &cache).await {
                        Ok(payload) => {
                            updates.send_replace(Some(payload.into()));
                        }
                        Err(error) => {
                            tracing::warn!(%error, "live rail refresh failed");
                            // stop serving the old snapshot so clients drop to
                            // polling and show the error instead of frozen data
                            updates.send_replace(None);
                        }
                    }
                }
            } => {}
        }
        // nobody is watching, so drop the cached payload rather than hand
        // the next viewer positions from whenever the last one left
        updates.send_replace(None);
    }
}

async fn fetch_payload(
    pool: &PgPool,
    cache: &QueryCache,
) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
    let (trains, board, feed_status) = tokio::join!(
        fetch_live_trains(pool, None),
        fetch_country_board_late_minutes(pool, 100, 45),
        rail_feed_status(pool, cache),
    );
    let trains = trains?;
    let board = board?;
    let payload = LiveRailPayload {
        live_trains: trains.into_iter().map(TrainPosition::from).collect(),
        country_board: board
            .into_iter()
            .map(|late_minutes| LiveBoardEvent { late_minutes })
            .collect(),
        rail_feed_status: feed_status.as_deref().map(Vec::as_slice),
    };
    Ok(serde_json::to_string(&payload)?)
}

pub async fn live_rail(Extension(rail): Extension<LiveRail>) -> Response {
    let Ok(permit) = rail.connections.try_acquire_owned() else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            "live rail connection limit reached",
        )
            .into_response();
    };

    let receiver = rail.updates.subscribe();
    rail.subscribed.notify_one();
    let stream = stream::unfold(
        (receiver, permit, true),
        |(mut receiver, permit, first)| async move {
            if !first {
                receiver.changed().await.ok()?;
            }
            // the producer clears the payload when it goes idle, so wait past
            // an empty value instead of ending the stream on it
            loop {
                let current = receiver.borrow_and_update().clone();
                if let Some(payload) = current {
                    let event = Ok::<_, Infallible>(Event::default().data(payload.as_ref()));
                    return Some((event, (receiver, permit, false)));
                }
                receiver.changed().await.ok()?;
            }
        },
    );
    (
        [(header::CACHE_CONTROL, "no-store")],
        Sse::new(stream).keep_alive(
            KeepAlive::new()
                .interval(Duration::from_secs(10))
                .text("keep-alive"),
        ),
    )
        .into_response()
}
