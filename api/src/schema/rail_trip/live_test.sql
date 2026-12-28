CREATE TEMP TABLE station_events (
    id bigint, train_code text, train_date date, station_code text, location_type char(1),
    origin text, destination text, scheduled_departure time, expected_departure time,
    scheduled_arrival time, expected_arrival time, last_location text, origin_time time, fetched_at timestamp
);
CREATE TEMP TABLE train_movements (
    id bigint GENERATED ALWAYS AS IDENTITY, train_code text, train_date date, location_code text,
    location_order int, location_type char(1), train_origin text, train_destination text,
    scheduled_departure time, expected_departure time, actual_departure time,
    scheduled_arrival time, expected_arrival time, actual_arrival time, fetched_at timestamp
);
INSERT INTO station_events VALUES
    (1, 'BOARD', '2026-12-27', 'FROM', 'S', '', '', '00:02', '00:05', '00:01', '00:04', 'Departed Clondalkin', '23:30', '2026-12-27 23:10'),
    (2, 'MOVED', '2026-12-27', 'FROM', 'S', '', '', '18:02', '18:05', '18:01', '18:04', 'Departed Start', '17:30', '2026-12-27 17:40');
INSERT INTO train_movements (train_code, train_date, location_code, location_order, location_type,
    scheduled_departure, expected_departure, actual_departure, scheduled_arrival, expected_arrival, fetched_at)
VALUES
    ('EARLY', '2026-12-27', 'FROM', 1, 'O', '17:25', '17:25', NULL, '00:00', '00:00', '2026-12-27 04:00'),
    ('CROSS', '2026-12-27', 'START', 1, 'O', '23:30', '23:30', '23:35', '00:00', '00:00', '2026-12-27 23:36'),
    ('CROSS', '2026-12-27', 'FROM', 2, 'S', '23:58', '00:03', '00:03', '23:57', '00:02', '2026-12-28 00:04'),
    ('CROSS', '2026-12-27', 'TO', 3, 'S', '00:15', '00:20', NULL, '00:14', '00:19', '2026-12-28 00:04'),
    ('MOVED', '2026-12-27', 'START', 1, 'O', '17:30', '17:30', '17:31', '00:00', '00:00', '2026-12-27 17:32'),
    ('AFTER', '2026-12-27', 'FROM', 1, 'O', '00:35', '00:36', '00:36', '00:00', '00:00', '2026-12-27 00:37');
