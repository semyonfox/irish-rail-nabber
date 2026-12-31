poll AS (
    SELECT MAX(last_seen_at) AS seen FROM bus_trip_update_freshness
    WHERE last_seen_at > COALESCE((
        SELECT fetched_at AT TIME ZONE 'UTC' FROM fetch_history
        WHERE endpoint = 'nta_trip_updates' AND status = 'success'
        ORDER BY fetched_at DESC OFFSET 1 LIMIT 1
    ), '-infinity'::timestamptz)
), current_trips AS MATERIALIZED (
    SELECT trip_id FROM bus_trip_update_freshness
    WHERE feed_version_id = $1 AND last_seen_at = (SELECT seen FROM poll)
      AND schedule_relationship IN ('SCHEDULED', 'CANCELED', 'CANCELLED', 'DELETED')
), candidates AS MATERIALIZED (
    SELECT DISTINCT trip_id FROM calls
    WHERE trip_id IN (SELECT trip_id FROM current_trips)
       OR EXISTS (SELECT FROM current_trips WHERE trip_id IS NULL)
), live AS MATERIALIZED (
    SELECT DISTINCT ON (c.trip_id, day)
           c.trip_id, day AS service_date,
           (day + time '12:00') AT TIME ZONE 'Europe/Dublin' - interval '12 hours' AS base,
           f.trip_instance_key, f.last_seen_at,
           f.schedule_relationship <> 'SCHEDULED' AS cancelled
    FROM candidates c
    CROSS JOIN LATERAL (
        SELECT COALESCE(departure_seconds, arrival_seconds) AS start_seconds
        FROM bus_timetable_stop_times
        WHERE feed_version_id = $1 AND trip_id = c.trip_id
        ORDER BY stop_sequence LIMIT 1
    ) first_call
    CROSS JOIN poll
    CROSS JOIN (VALUES (-1), (0), (1)) offsets(n)
    CROSS JOIN LATERAL (
        SELECT (poll.seen AT TIME ZONE 'Europe/Dublin')::date + n AS day
    ) dates
    CROSS JOIN LATERAL (VALUES (first_call.start_seconds), (NULL::int)) starts(seconds)
    JOIN LATERAL (
        SELECT trip_instance_key, last_seen_at, schedule_relationship
        FROM bus_trip_update_freshness
        WHERE feed_version_id = $1
        AND trip_instance_key = encode(sha256(convert_to(
            '{"service_date":"' || to_char(day, 'YYYY-MM-DD') ||
            '","start_time":' || COALESCE(starts.seconds::text, 'null') ||
            ',"trip_id":' || to_json(c.trip_id)::text || '}', 'UTF8')), 'hex')
        LIMIT 1
    ) f ON f.last_seen_at = poll.seen
    WHERE f.schedule_relationship IN ('SCHEDULED', 'CANCELED', 'CANCELLED', 'DELETED')
    ORDER BY c.trip_id, day, cancelled DESC, starts.seconds NULLS LAST
),
