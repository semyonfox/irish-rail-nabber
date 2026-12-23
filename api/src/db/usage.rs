use sqlx::PgPool;

/// Counts one request and returns today's total for the subject.
pub async fn record_daily_request(
    pool: &PgPool,
    subject: &str,
    role_snapshot: &str,
) -> Result<i64, sqlx::Error> {
    let mut tx = pool.begin().await?;
    sqlx::query("SET LOCAL synchronous_commit = off")
        .execute(&mut *tx)
        .await?;
    let usage = sqlx::query_scalar(
        "
        INSERT INTO api_daily_usage (for_date, subject, request_count, role_snapshot, updated_at)
        VALUES (CURRENT_DATE, $1, 1, $2, NOW())
        ON CONFLICT (for_date, subject)
        DO UPDATE SET
            request_count = api_daily_usage.request_count + 1,
            role_snapshot = EXCLUDED.role_snapshot,
            updated_at = NOW()
        RETURNING request_count
        ",
    )
    .bind(subject)
    .bind(role_snapshot)
    .fetch_one(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(usage)
}

pub async fn get_subject_usage(pool: &PgPool, subject: &str) -> Result<Option<i64>, sqlx::Error> {
    sqlx::query_scalar(
        "
        SELECT request_count
        FROM api_daily_usage
        WHERE for_date = CURRENT_DATE AND subject = $1
        ",
    )
    .bind(subject)
    .fetch_optional(pool)
    .await
}
