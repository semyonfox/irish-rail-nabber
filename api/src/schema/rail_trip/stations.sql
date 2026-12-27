SELECT f.station_desc AS from_name, t.station_desc AS to_name,
       clock.today, i.imported_at,
       COALESCE(clock.today BETWEEN i.window_start AND i.window_end, false) AS covered
FROM stations f CROSS JOIN stations t
CROSS JOIN (SELECT (NOW() AT TIME ZONE 'Europe/Dublin')::date AS today) clock
LEFT JOIN rail_timetable_import i ON true
WHERE f.station_code = $1 AND t.station_code = $2
