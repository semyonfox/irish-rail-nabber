use std::sync::Arc;

use async_graphql::{Context, Error, Object, Result, SimpleObject};
use sqlx::PgPool;

use crate::state::QueryCache;

#[derive(Default)]
pub struct BusPlacesQuery;

#[derive(Clone, SimpleObject, sqlx::FromRow)]
pub struct BusPlace {
    pub trip_id: String,
    pub stop_name: String,
    pub metres: i32,
    pub delay_minutes: Option<i32>,
}

#[Object]
impl BusPlacesQuery {
    #[graphql(complexity = 100)]
    async fn bus_places(&self, ctx: &Context<'_>) -> Result<Vec<BusPlace>> {
        let pool = ctx.data::<PgPool>()?;
        let places = ctx
            .data::<QueryCache>()?
            .bus_places
            .try_get_with((), async {
                sqlx::query_as::<_, BusPlace>(include_str!("bus_places.sql"))
                    .fetch_all(pool)
                    .await
                    .map(Arc::new)
            })
            .await
            .map_err(|error| Error::new(error.to_string()))?;
        Ok((*places).clone())
    }
}
