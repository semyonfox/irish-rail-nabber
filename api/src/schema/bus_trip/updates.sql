CROSS JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object(
        'sequence', s.stop_sequence, 'relationship', l.schedule_relationship,
        'arrival', COALESCE(EXTRACT(EPOCH FROM l.arrival_time - r.base)::bigint
            - COALESCE(s.arrival_seconds, s.departure_seconds), l.arrival_delay_seconds),
        'departure', COALESCE(EXTRACT(EPOCH FROM l.departure_time - r.base)::bigint
            - COALESCE(s.departure_seconds, s.arrival_seconds), l.departure_delay_seconds)
    ) ORDER BY s.stop_sequence DESC, l.fetched_at DESC) AS entries
    FROM bus_stop_live l
    JOIN LATERAL (
        SELECT stop_sequence, arrival_seconds, departure_seconds, COUNT(*) OVER () AS matches
        FROM bus_timetable_stop_times
        WHERE feed_version_id = $1 AND trip_id = r.trip_id AND stop_id = l.stop_id
          AND (l.stop_sequence IS NULL OR stop_sequence = l.stop_sequence)
    ) s ON s.matches = 1 AND s.stop_sequence <= alighting
    WHERE l.feed_version_id = $1 AND l.trip_instance_key = r.trip_instance_key
      AND NOT r.cancelled
) updates
