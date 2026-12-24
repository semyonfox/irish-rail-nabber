WITH changes AS (
    SELECT from_code, to_code, unnest(changes_s) AS change_s
    FROM rail_section_changes
    WHERE service_date >= $1::date - 28 AND service_date < $1
    ORDER BY from_code, to_code
), pairs AS (
    SELECT from_code, to_code, percentile_cont(0.5) WITHIN GROUP (ORDER BY change_s) AS median_s
    FROM changes
    GROUP BY from_code, to_code
    HAVING count(*) >= 20
)
SELECT p.*, f.station_desc AS from_name, t.station_desc AS to_name
FROM pairs p
JOIN stations f ON f.station_code = p.from_code
JOIN stations t ON t.station_code = p.to_code
