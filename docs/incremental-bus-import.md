# Incremental bus timetable import

Off by default. `BUS_INCREMENTAL_TIMETABLE_ENABLED=1` makes the bus collector store only the stop times and shape points that changed since the last timetable. Production reads its settings from `stack.yaml` in `server-stacks`, so the variable has to be listed there too.

The first import after switching on is still a full one if no timetable is loaded. After that, each new file is read into temporary, unlogged tables and compared in PostgreSQL. New and edited rows are added beside the last full copy, and the rows they replace are marked as ended. `valid_from` and `valid_until` give the range of versions a row applies to. The calendar, routes, stops and trips are still copied for every version, because live reports are tied to the version they came in under.

Read the timetable through `bus_timetable_stop_times` and `bus_timetable_shape_points`. They put a version back together, whichever way it was stored. `scripts/validate-deploy-contract.sh` rejects reads of the raw tables, which could miss rows.

Everything runs in one transaction. If the import is stopped at any point, the old timetable stays active and complete.

## What it saves

Measured on the 100 timetable files the collector kept from 14 September to 31 December 2026, which make 99 changes from one file to the next. On the middle day 3.3% of trips changed and the import would write 3.8% of the timetable. Trips expire or arrive under new ids and are almost never edited, 34 times in all. Some days are much bigger, because an operator's whole block of trips is replaced. Those days bring on a new full copy, 26 in the 99, so over the whole period it writes 3.4 times fewer rows.

## Old versions

A changed row needs its old and new value kept while a bus from the old timetable is still running. Once the stored changes and the new ones together pass a quarter of the timetable, the import writes a new full copy and starts again from there. So disk use stays under one full copy plus a quarter, except for the hours when the new full copy and the one it replaced both have buses running.

A full copy and its changes are cleared together by the regular cleanup, once none of those versions is active and their last running bus has finished. Reports and history are kept.

## Switching off

The next new file is a full import. Versions already stored as changes stay readable until their buses finish, so leave the views and the new columns in place.
