import { ROUTE_RELIABILITY } from "../graphql/queries";
import { formatPct } from "../utils/format";
import { usePollingQuery } from "../utils/usePollingQuery";
import RequestError from "./RequestError";
import { Card, DelayPill, Empty } from "./ui";

interface RailRoute {
  origin: string;
  destination: string;
  avgLateMinutes: number;
  onTimePct: number;
  trainCount: number;
}

function peopleAffected(route: RailRoute) {
  return Math.max(0, route.avgLateMinutes) * route.trainCount;
}

export default function RailRouteRankings() {
  const [{ data, fetching, error }, retry] = usePollingQuery<{ routeReliability: RailRoute[] }>({
    query: ROUTE_RELIABILITY,
    variables: { hours: 24, minTrains: 3 },
    pollInterval: 60_000,
  });
  const routes = [...(data?.routeReliability ?? [])].sort(
    (left, right) => peopleAffected(right) - peopleAffected(left),
  );
  return (
    <Card
      title="Lines with most delay"
      description="Last 24 hours. Busy lines rank higher than quiet ones with the same delay."
    >
      {error ? (
        <RequestError
          bare
          error={error}
          title="Line ranking unavailable"
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      {routes.length > 0 ? (
        <div className="responsive-table-frame overflow-auto">
          <table role="table" className="data-table responsive-table min-w-[520px]">
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">
                  Line
                </th>
                <th role="columnheader" scope="col" className="num">
                  Average delay
                </th>
                <th role="columnheader" scope="col" className="num">
                  Within 5 min
                </th>
                <th role="columnheader" scope="col" className="num">
                  Trains
                </th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {routes.map((route) => (
                <tr role="row" key={`${route.origin}-${route.destination}`}>
                  <td role="cell" data-label="Line" className="cell-main">
                    {route.origin} to {route.destination}
                  </td>
                  <td role="cell" data-label="Average delay" className="num">
                    <DelayPill minutes={route.avgLateMinutes} precise />
                  </td>
                  <td role="cell" data-label="Within 5 min" className="num">
                    {formatPct(route.onTimePct)}
                  </td>
                  <td role="cell" data-label="Trains" className="num text-muted">
                    {route.trainCount}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : !fetching && !error ? (
        <Empty>No trains recorded in the last 24 hours.</Empty>
      ) : null}
    </Card>
  );
}
