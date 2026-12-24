SELECT d.*, array_agg(a.id) AS ids, array_agg(a.subscriber_id) AS owners,
       a.mode, a.days, a.starts_at, a.ends_at,
       a.min_delay_minutes, a.quiet_start, a.quiet_end,
       prior.alert_number, prior.delay_minutes AS prior_delay,
       prior.cancelled AS prior_cancelled, last.last_decision, last.last_delay
FROM observations d
JOIN alerts a USING (from_codes, to_codes)
LEFT JOIN LATERAL (
    SELECT alert_number, delay_minutes, cancelled
    FROM rail_trip_alert_log
    WHERE subscriber_id = a.subscriber_id AND mode = a.mode AND service_date = d.service_date
      AND train_code = d.train_code AND alert_number IS NOT NULL
    ORDER BY alert_number DESC LIMIT 1
) prior ON true
LEFT JOIN LATERAL (
    SELECT decision AS last_decision, delay_minutes AS last_delay
    FROM rail_trip_alert_log
    WHERE subscriber_id = a.subscriber_id AND mode = a.mode AND service_date = d.service_date
      AND train_code = d.train_code AND alert_id = a.id
    ORDER BY id DESC LIMIT 1
) last ON true
WHERE CASE WHEN a.starts_at < a.ends_at THEN
          (d.departure AT TIME ZONE 'Europe/Dublin')::time >= a.starts_at AND
          (d.departure AT TIME ZONE 'Europe/Dublin')::time < a.ends_at
      ELSE (d.departure AT TIME ZONE 'Europe/Dublin')::time >= a.starts_at OR
           (d.departure AT TIME ZONE 'Europe/Dublin')::time < a.ends_at END
GROUP BY d.from_codes,d.to_codes,d.service_date,d.train_code,d.departure,d.cancelled_at,d.label,
         d.scheduled_departure,d.expected_departure,d.seconds,d.reported_at,d.source,d.departed,
         a.mode, a.days, a.starts_at, a.ends_at, a.min_delay_minutes, a.quiet_start, a.quiet_end,
         prior.alert_number, prior.delay_minutes, prior.cancelled, last.last_decision, last.last_delay
ORDER BY d.departure, a.min_delay_minutes, min(a.id::text)
