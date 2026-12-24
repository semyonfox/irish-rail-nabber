"""Score silent decisions against automatic rail departures, by service date."""

import argparse
import csv
import os
import sys
from datetime import date, timedelta

import psycopg

REPORT = """
WITH calls AS MATERIALIZED (
    SELECT DISTINCT ON (train_code,location_order)
        train_code,location_code,location_order,location_type,
        scheduled_departure,actual_departure,auto_departure
    FROM train_movements
    WHERE train_date=%(day)s AND fetched_at >= %(day)s::date-1 AND fetched_at < %(day)s::date+3
      AND location_type IN ('O','S','D')
    ORDER BY train_code,location_order,fetched_at DESC,id DESC
), truth AS MATERIALIZED (
    SELECT c.*, ((extract(epoch FROM actual_departure-scheduled_departure)::int + 129600)
                  %% 86400 - 43200) AS seconds,
        ((%(day)s::date + scheduled_departure +
           CASE WHEN scheduled_departure < time '04:00' AND EXISTS (
               SELECT FROM calls earlier WHERE earlier.train_code=c.train_code
                 AND earlier.location_order < c.location_order AND earlier.scheduled_departure >= time '18:00'
           ) THEN interval '1 day' ELSE interval '0' END) AT TIME ZONE 'Europe/Dublin') AS at
    FROM calls c WHERE auto_departure AND actual_departure IS NOT NULL AND scheduled_departure IS NOT NULL
), decisions AS MATERIALIZED (
    SELECT l.*, l.evidence->>'source' AS source, l.evidence->>'from' AS origin,
        l.decision IN ('delayed','delay_increased','cancelled') AS notified
    FROM rail_trip_alert_log l WHERE l.stage='log' AND service_date=%(day)s
), predictions AS (
    SELECT l.mode,l.source, CASE
        WHEN t.seconds IS NULL THEN 'unverified'
        WHEN l.cancelled THEN 'cancelled_but_ran'
        WHEN abs(l.delay_minutes*60-t.seconds)<=180 THEN 'right'
        WHEN l.delay_minutes*60<t.seconds THEN 'early' ELSE 'late' END AS outcome
    FROM decisions l
    LEFT JOIN LATERAL (
        SELECT seconds FROM truth t WHERE l.mode='rail' AND t.train_code=l.train_code
          AND t.location_code=ANY(ARRAY[l.origin, l.evidence->>'alternate'])
        ORDER BY abs(extract(epoch FROM t.at-l.scheduled_departure)) LIMIT 1
    ) t ON true
    WHERE l.notified
), missed AS (
    SELECT DISTINCT ON (a.subscriber_id,t.train_code)
        'rail'::text AS mode, coalesce(last.source,'no_report') AS source, 'missed' AS outcome
    FROM truth t JOIN rail_trip_alerts a ON a.mode='rail' AND t.location_code=ANY(a.from_codes)
    JOIN rail_push_subscribers s ON s.id=a.subscriber_id
    CROSS JOIN LATERAL (SELECT t.at AT TIME ZONE 'Europe/Dublin' AS local_time) local
    LEFT JOIN LATERAL (
        SELECT source FROM decisions l WHERE l.alert_id=a.id AND l.train_code=t.train_code
        ORDER BY l.id DESC LIMIT 1
    ) last ON true
    WHERE t.seconds>=a.min_delay_minutes*60 AND a.updated_at<=t.at
      AND EXISTS (SELECT FROM calls dst WHERE dst.train_code=t.train_code
          AND dst.location_order>t.location_order AND dst.location_code=ANY(a.to_codes))
      AND EXISTS (SELECT FROM trip_alert_silent_checks WHERE checked_at BETWEEN
          greatest(a.updated_at,t.at-interval '30 minutes') AND t.at+make_interval(secs=>t.seconds))
      AND NOT EXISTS (SELECT FROM decisions l WHERE l.mode='rail' AND l.train_code=t.train_code
          AND l.subscriber_id=a.subscriber_id AND (l.notified OR l.decision IN ('quiet','recovery')))
      AND CASE WHEN a.starts_at<a.ends_at THEN
          local_time::time>=a.starts_at AND local_time::time<a.ends_at
          ELSE local_time::time>=a.starts_at OR local_time::time<a.ends_at END
      AND extract(isodow FROM local_time::date -
          CASE WHEN a.ends_at<a.starts_at AND local_time::time<a.ends_at THEN 1 ELSE 0 END)=ANY(a.days)
    ORDER BY a.subscriber_id,t.train_code,t.at
), latest AS (
    SELECT DISTINCT ON (subscriber_id,mode,train_code) mode,source,decision
    FROM decisions WHERE subscriber_id IS NOT NULL AND (notified OR decision IN ('quiet','recovery'))
    ORDER BY subscriber_id,mode,train_code,id DESC
), outcomes AS (
    SELECT * FROM predictions UNION ALL SELECT * FROM missed
    UNION ALL SELECT mode,source,decision FROM latest WHERE decision IN ('quiet','recovery')
)
SELECT mode,source,outcome,count(*) FROM outcomes GROUP BY 1,2,3 ORDER BY 1,2,3
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", nargs="?", type=date.fromisoformat)
    args = parser.parse_args()
    end = args.end or args.start
    if not 0 <= (end - args.start).days < 30:
        parser.error("choose up to 30 service dates")
    out = csv.writer(sys.stdout)
    out.writerow(["day", "mode", "source", "outcome", "count"])
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as db:
        db.read_only = True
        db.execute("SET statement_timeout='60s'")
        db.execute("SET max_parallel_workers_per_gather=0")
        day = args.start
        while day <= end:
            for row in db.execute(REPORT, {"day": day}):
                out.writerow([day, *row])
            day += timedelta(days=1)


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error:
        sys.exit("Could not read the silent checks")
