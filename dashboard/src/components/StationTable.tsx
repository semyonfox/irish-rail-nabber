import { useMemo, useState } from "react";
import { flexRender, type SortingState } from "@tanstack/react-table";
import {
  getCoreRowModel,
  getSortedRowModel,
  legacyCreateColumnHelper,
  useLegacyTable,
} from "@tanstack/react-table/legacy";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/useAuth";
import { STATION_DELAY_STATS } from "../graphql/queries";
import { usePollingQuery } from "../utils/usePollingQuery";
import { formatPct } from "../utils/format";
import Picker from "./Picker";
import RequestError from "./RequestError";
import { DelayPill, Empty, Icon, SearchInput, Segmented } from "./ui";

interface StationStats {
  stationCode: string;
  stationDesc: string;
  avgLateMinutes: number;
  maxLateMinutes: number;
  onTimePct: number;
  totalEvents: number;
}

interface StationDelayStatsData {
  stationDelayStats: StationStats[];
}

const col = legacyCreateColumnHelper<StationStats>();

const hoursOptions = [
  { value: 6, label: "6 hours" },
  { value: 24, label: "24 hours" },
  { value: 72, label: "3 days" },
  { value: 168, label: "7 days" },
];

const sortOptions = [
  { value: "stationDesc:asc", label: "Station name, A to Z" },
  { value: "stationDesc:desc", label: "Station name, Z to A" },
  { value: "avgLateMinutes:desc", label: "Average delay, highest first" },
  { value: "avgLateMinutes:asc", label: "Average delay, lowest first" },
  { value: "maxLateMinutes:desc", label: "Worst delay, highest first" },
  { value: "maxLateMinutes:asc", label: "Worst delay, lowest first" },
  { value: "onTimePct:desc", label: "Within 5 min, highest first" },
  { value: "onTimePct:asc", label: "Within 5 min, lowest first" },
  { value: "totalEvents:desc", label: "Stops observed, most first" },
  { value: "totalEvents:asc", label: "Stops observed, fewest first" },
];

export default function StationTable({
  onStationSelect,
}: {
  onStationSelect?: (station: Pick<StationStats, "stationCode" | "stationDesc">) => void;
} = {}) {
  const [sorting, setSorting] = useState<SortingState>([{ id: "avgLateMinutes", desc: true }]);
  const [search, setSearch] = useState("");
  const [hours, setHours] = useState(24);
  const { user, loading: authLoading } = useAuth();
  const paid = user?.role === "coffee" || user?.role === "pro" || user?.role === "admin";

  const [{ data, fetching, error, operation }, retry] = usePollingQuery<StationDelayStatsData>({
    query: STATION_DELAY_STATS,
    variables: { hours, limit: 200 },
    pollInterval: 30000,
    pause: !paid,
  });

  const columns = useMemo(
    () =>
      col.columns([
        col.accessor("stationDesc", {
          header: "Station",
          cell: (info) => (
            <span className="flex items-center gap-2">
              {onStationSelect ? (
                <button
                  type="button"
                  className="station-board-link"
                  aria-label={`Open ${info.getValue()} departures`}
                  onClick={() => onStationSelect(info.row.original)}
                >
                  {info.getValue()}
                </button>
              ) : (
                <span className="cell-main">{info.getValue()}</span>
              )}
              <span className="chip">{info.row.original.stationCode}</span>
            </span>
          ),
        }),
        col.accessor("avgLateMinutes", {
          header: "Average delay",
          cell: (info) => <DelayPill minutes={info.getValue()} precise />,
        }),
        col.accessor("maxLateMinutes", {
          header: "Worst delay",
          cell: (info) => `+${info.getValue()} min`,
        }),
        col.accessor("onTimePct", {
          header: "Within 5 min",
          cell: (info) => formatPct(info.getValue()),
        }),
        col.accessor("totalEvents", {
          header: "Stops observed",
          cell: (info) => <span className="text-muted">{info.getValue().toLocaleString()}</span>,
        }),
      ]),
    [onStationSelect],
  );

  const needle = search.trim().toLowerCase();
  const loadedHours =
    typeof operation?.variables?.hours === "number" ? operation.variables.hours : hours;
  const pendingWindow = fetching && loadedHours !== hours;

  const rows = useMemo(() => {
    const all = data?.stationDelayStats ?? [];
    if (!needle) return all;
    return all.filter(
      (station) =>
        station.stationDesc.toLowerCase().includes(needle) ||
        station.stationCode.toLowerCase().includes(needle),
    );
  }, [data?.stationDelayStats, needle]);

  const table = useLegacyTable({
    data: rows,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    enableSortingRemoval: false,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  const sorted = `${sorting[0].id}:${sorting[0].desc ? "desc" : "asc"}`;

  if (authLoading) {
    return <Empty>Loading station data…</Empty>;
  }

  if (!paid) {
    return (
      <Empty>
        Station delay rankings are included with Coffee Club and Pro.{" "}
        <Link to="/pricing">See plans</Link>
      </Empty>
    );
  }

  if (fetching && !data) {
    return <Empty>Loading station data…</Empty>;
  }

  if (error && !data) {
    return (
      <RequestError
        bare
        error={error}
        onRetry={() => retry({ requestPolicy: "network-only" })}
        title="Station data unavailable"
      />
    );
  }

  return (
    <div>
      {error ? (
        <RequestError
          bare
          error={error}
          title="Station updates unavailable. Showing last loaded data."
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      <div className="flex flex-wrap items-center gap-2 px-5 py-4">
        <SearchInput
          value={search}
          onChange={setSearch}
          placeholder="Search station name or code"
          label="Filter stations"
          className="w-full sm:w-72"
        />
        <Segmented
          label="Statistics window"
          options={hoursOptions}
          value={hours}
          onChange={setHours}
        />
        <Picker
          label="Sort stations"
          className="control picker-trigger w-full sm:w-auto"
          value={sorted}
          options={sortOptions}
          placeholder="Sort by"
          emptyText="No matching order."
          onChange={({ value }) => {
            const [id, direction] = value.split(":");
            setSorting([{ id, desc: direction === "desc" }]);
          }}
        >
          <span className="picker-value">
            <span className="text-muted">Sort </span>
            {sortOptions.find((option) => option.value === sorted)?.label}
          </span>
          <Icon name="sortDown" />
        </Picker>
        <span className="ml-auto text-[13px] text-muted" role="status">
          {pendingWindow
            ? `Loading ${hours}-hour statistics. Showing ${loadedHours}-hour results.`
            : `${rows.length} stations in the ${loadedHours}-hour results`}
        </span>
      </div>
      <div
        className="responsive-table-frame overflow-auto"
        tabIndex={0}
        role="region"
        aria-label="Station performance table"
        aria-busy={fetching}
      >
        <table role="table" className="data-table responsive-table min-w-[720px]">
          <caption className="sr-only">
            Station performance over {loadedHours} hours. Select a station to open departures.
          </caption>
          <thead role="rowgroup">
            {table.getHeaderGroups().map((hg) => (
              <tr role="row" key={hg.id}>
                {hg.headers.map((h) => {
                  const sorted = h.column.getIsSorted();
                  return (
                    <th
                      role="columnheader"
                      scope="col"
                      key={h.id}
                      className={h.column.id === "stationDesc" ? "" : "num"}
                      aria-sort={
                        sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : "none"
                      }
                    >
                      <span className="sm:hidden">
                        {flexRender(h.column.columnDef.header, h.getContext())}
                      </span>
                      <button
                        type="button"
                        className="sort-btn hidden sm:inline-flex"
                        onClick={h.column.getToggleSortingHandler()}
                      >
                        {flexRender(h.column.columnDef.header, h.getContext())}
                        <Icon
                          name={
                            sorted === "asc" ? "sortUp" : sorted === "desc" ? "sortDown" : "sort"
                          }
                        />
                      </button>
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody role="rowgroup">
            {table.getRowModel().rows.map((row) => (
              <tr role="row" key={row.id}>
                {row.getVisibleCells().map((cell) => (
                  <td
                    role="cell"
                    key={cell.id}
                    data-label={
                      cell.column.id === "stationDesc"
                        ? undefined
                        : typeof cell.column.columnDef.header === "string"
                          ? cell.column.columnDef.header
                          : cell.column.id
                    }
                    className={cell.column.id === "stationDesc" ? "" : "num"}
                  >
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </td>
                ))}
              </tr>
            ))}
            {table.getRowModel().rows.length === 0 ? (
              <tr role="row">
                <td role="cell" colSpan={columns.length} className="py-12 text-center text-muted">
                  {needle
                    ? `No stations match “${search.trim()}” in the loaded results.`
                    : `No station performance records were returned for the ${loadedHours}-hour results.`}
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}
