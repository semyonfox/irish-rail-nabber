WITH booked AS (
    SELECT lag(station_code) OVER journey AS from_code, station_code AS to_code,
           arrival_delay_s - lag(departure_delay_s) OVER journey AS change_s,
           lag(auto_arrival) OVER journey AS previous_auto, auto_arrival, valid_arrival
    FROM rail_calls
    WHERE service_date >= $1::date - 28 AND service_date < $1
      AND (scheduled_arrival IS NOT NULL OR actual_arrival IS NOT NULL OR auto_arrival)
    WINDOW journey AS (PARTITION BY service_date, train_code ORDER BY stop_order)
), pairs AS (
    SELECT from_code, to_code, percentile_cont(0.5) WITHIN GROUP (ORDER BY change_s) AS median_s
    FROM booked
    WHERE previous_auto AND auto_arrival AND valid_arrival
      AND from_code <> to_code AND abs(change_s) <= 3600
    GROUP BY from_code, to_code
    HAVING count(*) >= 20
)
SELECT p.*, f.station_desc AS from_name, t.station_desc AS to_name
FROM pairs p
JOIN stations f ON f.station_code = p.from_code
JOIN stations t ON t.station_code = p.to_code
