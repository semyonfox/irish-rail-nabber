use std::{
    collections::BTreeMap,
    sync::{Arc, LazyLock},
};

use async_graphql::SimpleObject;
use chrono::{NaiveDateTime, SecondsFormat};
use serde::Serialize;
use sqlx::PgPool;

use crate::state::QueryCache;

static THRESHOLDS: LazyLock<BTreeMap<String, i32>> = LazyLock::new(|| {
    let mut defaults: BTreeMap<String, i32> =
        serde_json::from_str(include_str!("../../feed-stale-seconds.json"))
            .expect("valid rail feed defaults");

    if let Ok(overrides) = std::env::var("FEED_STALE_SECONDS") {
        for (endpoint, seconds) in overrides.split(',').filter_map(|item| item.split_once('=')) {
            if let Some(threshold) = defaults.get_mut(endpoint.trim()) {
                match seconds.trim().parse() {
                    Ok(seconds) => *threshold = seconds,
                    Err(_) => tracing::warn!(endpoint = endpoint.trim(), "invalid feed threshold"),
                }
            }
        }
    }

    defaults
});

#[derive(Clone, SimpleObject, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RailFeedStatus {
    pub(super) endpoint: String,
    pub(super) last_success_at: Option<String>,
    pub(super) stale: bool,
}

pub async fn rail_feed_status(pool: &PgPool, cache: &QueryCache) -> Option<Vec<RailFeedStatus>> {
    let result = cache
        .rail_feed_status
        .try_get_with((), async {
            let (endpoints, seconds): (Vec<_>, Vec<_>) = THRESHOLDS
                .iter()
                .map(|(key, value)| (key.as_str(), *value))
                .unzip();

            let rows = sqlx::query_as::<_, (String, Option<NaiveDateTime>, bool)>(
                "SELECT feed.endpoint, latest.fetched_at,
                        COALESCE(
                            (NOW() AT TIME ZONE 'UTC') - latest.fetched_at
                                > make_interval(secs => feed.stale_seconds),
                            TRUE
                        )
                 FROM unnest($1::text[], $2::int[]) AS feed(endpoint, stale_seconds)
                 LEFT JOIN LATERAL (
                     SELECT fetched_at FROM fetch_history
                     WHERE endpoint = feed.endpoint AND status = 'success'
                     ORDER BY fetched_at DESC LIMIT 1
                 ) latest ON TRUE
                 ORDER BY feed.endpoint",
            )
            .bind(endpoints)
            .bind(seconds)
            .fetch_all(pool)
            .await?;

            Ok::<_, sqlx::Error>(Arc::new(
                rows.into_iter()
                    .map(|(endpoint, fetched_at, stale)| RailFeedStatus {
                        endpoint,
                        last_success_at: fetched_at
                            .map(|at| at.and_utc().to_rfc3339_opts(SecondsFormat::Secs, true)),
                        stale,
                    })
                    .collect(),
            ))
        })
        .await;

    match result {
        Ok(feeds) => Some((*feeds).clone()),
        Err(error) => {
            tracing::warn!(%error, "rail feed freshness unavailable");
            None
        }
    }
}
