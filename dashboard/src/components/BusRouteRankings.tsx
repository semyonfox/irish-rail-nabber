import { useState } from "react";
import { Link } from "react-router-dom";
import { BUS_LIVE_OVERVIEW } from "../graphql/queries";
import { busRoutePath } from "../utils/busHistory";
import { usePollingQuery } from "../utils/usePollingQuery";
import RequestError from "./RequestError";
import { Card, DelayPill, Empty, SearchInput, Segmented } from "./ui";

interface BusRouteDelay {
  feedVersionId: number;
  routeId: string;
  routeShortName: string | null;
  routeLongName: string | null;
  operatorName: string | null;
  avgDelaySeconds: number;
  onTimePct: number;
  sampleCount: number;
}

export default function BusRouteRankings() {
  const [hours, setHours] = useState(24);
  const [search, setSearch] = useState("");
  const [{ data, fetching, error }, retry] = usePollingQuery<{ busRouteDelays: BusRouteDelay[] }>({
    query: BUS_LIVE_OVERVIEW,
    variables: {
      stopId: "",
      includeBoard: false,
      includeVehicles: false,
      includeShapes: false,
      includeDelays: true,
      hours,
      routeLimit: 100,
    },
    pollInterval: 60_000,
  });
  const needle = search.trim().toLowerCase();
  const routes = (data?.busRouteDelays ?? []).filter((route) =>
    `${route.routeShortName} ${route.routeLongName} ${route.operatorName}`
      .toLowerCase()
      .includes(needle),
  );
  return (
    <Card
      title="Routes running latest"
      description="Up to 100 routes by average delay. These are the NTA’s predictions, not measured arrivals."
    >
      <div className="card-body flex flex-wrap items-center gap-3">
        <SearchInput
          value={search}
          onChange={setSearch}
          label="Filter routes"
          placeholder="Route, destination or company"
        />
        <Segmented
          label="Route ranking window"
          options={[
            { value: 6, label: "6 hours" },
            { value: 24, label: "24 hours" },
            { value: 72, label: "3 days" },
          ]}
          value={hours}
          onChange={setHours}
        />
        <span className="text-xs text-muted" role="status">
          {fetching ? "Updating routes…" : `${routes.length} routes shown`}
        </span>
      </div>
      {error ? (
        <RequestError
          bare
          error={error}
          title="Route ranking unavailable"
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      {routes.length > 0 ? (
        <div className="responsive-table-frame overflow-auto">
          <table role="table" className="data-table responsive-table min-w-[560px]">
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">
                  Route
                </th>
                <th role="columnheader" scope="col">
                  Company
                </th>
                <th role="columnheader" scope="col" className="num">
                  Average delay
                </th>
                <th role="columnheader" scope="col" className="num">
                  Within 5 min
                </th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {routes.map((route) => (
                <tr role="row" key={`${route.feedVersionId}:${route.routeId}`}>
                  <td role="cell" data-label="Route">
                    <span className="flex items-center gap-3">
                      <span className="bus-route-chip">{route.routeShortName || "Bus"}</span>
                      <span>
                        <Link
                          className="cell-main underline"
                          to={busRoutePath(route.feedVersionId, route.routeId)}
                        >
                          {route.routeLongName || "Unnamed route"}
                        </Link>
                        {route.sampleCount < 50 ? (
                          <small className="block text-muted">Few reports, so a rough figure</small>
                        ) : null}
                      </span>
                    </span>
                  </td>
                  <td role="cell" data-label="Company" className="text-muted">
                    {route.operatorName || "Unknown"}
                  </td>
                  <td role="cell" data-label="Average delay" className="num">
                    <DelayPill minutes={route.avgDelaySeconds / 60} precise />
                  </td>
                  <td role="cell" data-label="Within 5 min" className="num">
                    {route.onTimePct.toFixed(1)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : !fetching && !error ? (
        <Empty>{needle ? "No routes match." : "No bus delays have been recorded yet."}</Empty>
      ) : null}
    </Card>
  );
}
