CREATE TEMP TABLE stations (station_code text, station_desc text);
INSERT INTO stations VALUES ('GCDK','Grand Canal Dock'), ('LDWNE','Lansdowne Road');

CREATE TEMP TABLE rail_calls (
    service_date date, train_code text, stop_order int, station_code text,
    scheduled_arrival time, actual_arrival time, auto_arrival boolean, valid_arrival boolean,
    arrival_delay_s int, departure_delay_s int
);
INSERT INTO rail_calls
SELECT date '2026-10-21', n::text, i, code, NULL, NULL, i <> 2, i = 3, arr, dep
FROM generate_series(1,20) n
CROSS JOIN (VALUES (1,'GCDK',NULL,60), (2,'POINT',NULL,120), (3,'LDWNE',12,NULL)) c(i,code,arr,dep);

CREATE TEMP TABLE train_movements (
    id bigserial, train_date date DEFAULT '2026-10-22', train_code text, location_order int,
    location_type text, location_code text, fetched_at timestamp, auto_arrival boolean,
    scheduled_departure time, actual_departure time, scheduled_arrival time, actual_arrival time
);
WITH losses(train, dep, arr, report, dep_s, arr_s) AS (
    VALUES ('E206',time '07:58:48',time '08:08:06',time '08:08:41',738,1176),
           ('E104','08:02:30','08:20:36','08:21:22',540,1506),
           ('E207','08:14:42','08:30:18','08:31:08',612,1398),
           ('P604','08:36:54','08:43:42','08:44:03',984,1272),
           ('E105','08:42:06','08:48:36','08:49:28',996,1266)
)
INSERT INTO train_movements (train_code, location_order, location_type, location_code, fetched_at,
                             auto_arrival, scheduled_departure, actual_departure, scheduled_arrival, actual_arrival)
SELECT train, 1, 'O', 'GCDK', date '2026-10-22' + dep - interval '1 hour', true,
       dep - dep_s * interval '1 second', dep, NULL, NULL FROM losses
UNION ALL
SELECT train, 2, 'D', 'LDWNE', date '2026-10-22' + report - interval '1 hour', true,
       NULL, NULL, arr - arr_s * interval '1 second', arr FROM losses;

INSERT INTO train_movements (train_code, location_order, location_type, location_code,
                             fetched_at, auto_arrival, scheduled_arrival, actual_arrival)
VALUES ('E206',2,'D','LDWNE','2026-10-22 07:10',true,'07:48:30','08:08:06'),
       ('E207',2,'D','LDWNE','2026-10-22 07:14',false,'08:07:00',NULL);

INSERT INTO train_movements (train_code, location_order, location_type, location_code, fetched_at, actual_departure)
SELECT train, i, kind, CASE WHEN (train = 'E907') = (i = 1) THEN 'LDWNE' ELSE 'GCDK' END,
       timestamp '2026-10-22 06:40', dep
FROM (VALUES ('E208'),('E205'),('E213'),('E212'),('E907')) s(train)
CROSS JOIN (VALUES (1,'O',time '07:40'), (2,'D',NULL)) c(i,kind,dep);

CREATE TEMP TABLE rail_timetable_calls (
    service_date date, trip_id text, station_code text, stop_order int, departure timestamptz
);
INSERT INTO rail_timetable_calls VALUES
    ('2026-10-22','next','GCDK',1,'2026-10-22 08:25Z'),
    ('2026-10-22','next','LDWNE',2,'2026-10-22 08:30Z');
