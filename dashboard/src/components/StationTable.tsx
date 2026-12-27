import { useMemo, useState, type ReactNode } from "react";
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

type SortKey = Exclude<keyof StationStats, "stationCode">;

const columns: { key: SortKey; header: string; cell?: (station: StationStats) => ReactNode }[] = [
  { key: "stationDesc", header: "Station" },
  {
    key: "avgLateMinutes",
    header: "Average delay",
    cell: (station) => <DelayPill minutes={station.avgLateMinutes} precise />,
  },
  {
    key: "maxLateMinutes",
    header: "Worst delay",
    cell: (station) => `+${station.maxLateMinutes} min`,
  },
  { key: "onTimePct", header: "Within 5 min", cell: (station) => formatPct(station.onTimePct) },
  {
    key: "totalEvents",
    header: "Stops observed",
    cell: (station) => <span className="text-muted">{station.totalEvents.toLocaleString()}</span>,
  },
];

function compare(left: StationStats, right: StationStats, key: SortKey) {
  return key === "stationDesc"
    ? left.stationDesc.localeCompare(right.stationDesc, "en-IE")
    : left[key] - right[key];
}

const hoursOptions = [
  { value: 6, label: "6 hours" },
  { value: 24, label: "24 hours" },
  { value: 72, label: "3 days" },
  { value: 168, label: "7 days" },
];

const sortOptions: { key: SortKey; desc: boolean; label: string }[] = [
  { key: "stationDesc", desc: false, label: "Station name, A to Z" },
  { key: "stationDesc", desc: true, label: "Station name, Z to A" },
  { key: "avgLateMinutes", desc: true, label: "Average delay, highest first" },
  { key: "avgLateMinutes", desc: false, label: "Average delay, lowest first" },
  { key: "maxLateMinutes", desc: true, label: "Worst delay, highest first" },
  { key: "maxLateMinutes", desc: false, label: "Worst delay, lowest first" },
  { key: "onTimePct", desc: true, label: "Within 5 min, highest first" },
  { key: "onTimePct", desc: false, label: "Within 5 min, lowest first" },
  { key: "totalEvents", desc: true, label: "Stops observed, most first" },
  { key: "totalEvents", desc: false, label: "Stops observed, fewest first" },
];

export default function StationTable({
  onStationSelect,
}: {
  onStationSelect?: (station: Pick<StationStats, "stationCode" | "stationDesc">) => void;
} = {}) {
  const [sorting, setSorting] = useState<{ key: SortKey; desc: boolean }>({
    key: "avgLateMinutes",
    desc: true,
  });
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

  const needle = search.trim().toLowerCase();
  const loadedHours =
    typeof operation?.variables?.hours === "number" ? operation.variables.hours : hours;
  const pendingWindow = fetching && loadedHours !== hours;

  const rows = useMemo(
    () =>
      (data?.stationDelayStats ?? [])
        .filter(
          (station) =>
            station.stationDesc.toLowerCase().includes(needle) ||
            station.stationCode.toLowerCase().includes(needle),
        )
        .sort((left, right) => compare(left, right, sorting.key) * (sorting.desc ? -1 : 1)),
    [data?.stationDelayStats, needle, sorting],
  );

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
          value={`${sorting.key}:${sorting.desc}`}
          options={sortOptions.map(({ key, desc, label }) => ({ value: `${key}:${desc}`, label }))}
          placeholder="Sort by"
          emptyText="No matching order."
          onChange={({ value }) => {
            const option = sortOptions.find(({ key, desc }) => `${key}:${desc}` === value);
            if (option) setSorting(option);
          }}
        >
          <span className="picker-value">
            <span className="text-muted">Sort </span>
            {
              sortOptions.find(({ key, desc }) => key === sorting.key && desc === sorting.desc)
                ?.label
            }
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
            <tr role="row">
              {columns.map(({ key, header }) => {
                const active = sorting.key === key;
                return (
                  <th
                    role="columnheader"
                    scope="col"
                    key={key}
                    className={key === "stationDesc" ? "" : "num"}
                    aria-sort={active ? (sorting.desc ? "descending" : "ascending") : "none"}
                  >
                    <span className="sm:hidden">{header}</span>
                    <button
                      type="button"
                      className="sort-btn hidden sm:inline-flex"
                      onClick={() =>
                        setSorting({ key, desc: active ? !sorting.desc : key !== "stationDesc" })
                      }
                    >
                      {header}
                      <Icon name={active ? (sorting.desc ? "sortDown" : "sortUp") : "sort"} />
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody role="rowgroup">
            {rows.map((station) => (
              <tr role="row" key={station.stationCode}>
                <td role="cell">
                  <span className="flex items-center gap-2">
                    {onStationSelect ? (
                      <button
                        type="button"
                        className="station-board-link"
                        aria-label={`Open ${station.stationDesc} departures`}
                        onClick={() => onStationSelect(station)}
                      >
                        {station.stationDesc}
                      </button>
                    ) : (
                      <span className="cell-main">{station.stationDesc}</span>
                    )}
                    <span className="chip">{station.stationCode}</span>
                  </span>
                </td>
                {columns.slice(1).map(({ key, header, cell }) => (
                  <td role="cell" key={key} data-label={header} className="num">
                    {cell?.(station)}
                  </td>
                ))}
              </tr>
            ))}
            {rows.length === 0 ? (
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
