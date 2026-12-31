import { useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useAuth } from "../auth/useAuth";
import { BUS_DELAY_HISTORY } from "../graphql/queries";
import {
  busHistoryMaxHours,
  busHistoryRanges,
  busHistoryResolution,
  summarizeBusHistory,
  type BusHistoryPoint,
} from "../utils/busHistory";
import { busDateTime } from "../utils/busRealtime";
import { CHART, CHART_TOOLTIP_STYLE } from "../utils/format";
import { usePollingQuery } from "../utils/usePollingQuery";
import RequestError from "./RequestError";
import { Card, ChartLegend, Empty, Segmented } from "./ui";

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;

// daily buckets start at midnight UTC, so label them in UTC to keep the date right
const dayFormat = new Intl.DateTimeFormat("en-IE", {
  timeZone: "UTC",
  month: "short",
  day: "numeric",
  year: "numeric",
});

function minutes(seconds: number | null) {
  return seconds === null ? "—" : `${(seconds / 60).toFixed(1)} min`;
}

export default function BusHistoryPanel({
  routeId,
  stopId,
  feedVersionId,
}: {
  routeId?: string;
  stopId?: string;
  feedVersionId?: number;
}) {
  const { user } = useAuth();
  const maxHours = busHistoryMaxHours(user?.role, "delays");
  const [selectedHours, setHours] = useState(24);
  const hours = Math.min(selectedHours, maxHours);
  const resolution = busHistoryResolution(hours);
  const daily = resolution === "DAY";
  const bucketMs = daily ? DAY_MS : HOUR_MS;
  const format = daily ? dayFormat : busDateTime;
  const [result, retry] = usePollingQuery<{
    busDelayHistory: BusHistoryPoint[];
  }>({
    query: BUS_DELAY_HISTORY,
    variables: { routeId, stopId, feedVersionId, hours, resolution },
    // daily buckets barely move, so refresh them far less often
    pollInterval: daily ? 900_000 : 60_000,
  });
  const { data, fetching, error } = result;
  // urql keeps the previous result while another window loads, and hourly points
  // drawn as days would be wrong, so only show data fetched for this selection
  const current =
    result.operation?.variables?.hours === hours &&
    result.operation?.variables?.resolution === resolution;
  const points = current ? (data?.busDelayHistory ?? []) : [];
  const summary = summarizeBusHistory(points);

  // a gap marker keeps the line from bridging periods with no reported data
  const chartData: { time: number; average: number | null; p95: number | null }[] = [];
  for (const point of points) {
    const time = Date.parse(point.bucket);
    const previous = chartData.at(-1);
    if (previous && time - previous.time > bucketMs) {
      chartData.push({ time: previous.time + bucketMs, average: null, p95: null });
    }
    chartData.push({
      time,
      average: point.avgDelaySeconds / 60,
      p95: point.p95DelaySeconds / 60,
    });
  }

  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="hidden min-w-0 sm:block">
          <Segmented
            label="Bus history window"
            options={busHistoryRanges(maxHours)}
            value={hours}
            onChange={setHours}
          />
        </div>
        <select
          className="control min-h-11 sm:!hidden"
          aria-label="Bus history window"
          value={hours}
          onChange={(event) => setHours(Number(event.target.value))}
        >
          {busHistoryRanges(maxHours).map((range) => (
            <option key={range.value} value={range.value}>
              Last {range.label}
            </option>
          ))}
        </select>
        <span className="text-xs text-muted" role="status">
          {fetching ? "Updating history…" : ""}
        </span>
      </div>
      {error && (
        <RequestError
          error={error}
          onRetry={() => retry({ requestPolicy: "network-only" })}
          title={
            current && data
              ? "History refresh failed. Showing last loaded data."
              : "Bus history unavailable"
          }
        />
      )}
      {summary.avgDelaySeconds !== null && summary.onTimePct !== null ? (
        <p className="data-sentence">
          {summary.onTimePct.toFixed(0)}% of buses were between 1 minute early and 5 minutes late,
          and the average was {minutes(summary.avgDelaySeconds)} late.
        </p>
      ) : null}
      <Card
        title="Delay history"
        description="Reported predictions weighted by observations. These are not confirmed arrival times. Gaps mean no data was reported."
      >
        {!current || (!data && fetching) ? (
          <Empty>Loading bus history…</Empty>
        ) : points.length === 0 ? (
          <Empty>No predictions were recorded for this selection.</Empty>
        ) : (
          <div className="card-body">
            <ChartLegend
              items={[
                { label: "Average delay", color: CHART.series1 },
                { label: "1 in 20 later than this", color: CHART.series2 },
              ]}
            />
            <ResponsiveContainer width="100%" height={280}>
              <LineChart
                aria-label="Delay history"
                data={chartData}
                margin={{ top: 10, right: 38, left: 0, bottom: 0 }}
              >
                <CartesianGrid stroke={CHART.grid} vertical={false} />
                <XAxis
                  dataKey="time"
                  type="number"
                  domain={["dataMin", "dataMax"]}
                  stroke={CHART.axis}
                  fontSize={12}
                  tickFormatter={(value: number) => format.format(value)}
                  minTickGap={70}
                />
                <YAxis unit="m" stroke={CHART.axis} fontSize={12} width={48} />
                <Tooltip
                  contentStyle={CHART_TOOLTIP_STYLE}
                  itemStyle={{ color: CHART.ink }}
                  labelFormatter={(value) => format.format(Number(value))}
                  formatter={(value) => `${Number(value).toFixed(1)} min`}
                />
                <Line
                  dataKey="average"
                  name="Average"
                  stroke={CHART.series1}
                  dot={false}
                  isAnimationActive={false}
                />
                <Line
                  dataKey="p95"
                  name="1 in 20 later than this"
                  stroke={CHART.series2}
                  dot={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </Card>
      {points.length > 0 && (
        <details className="card figures">
          <summary>See the figures {daily ? "by day" : "by hour"}</summary>
          <div className="responsive-table-frame max-h-96 overflow-auto">
            <table role="table" className="data-table responsive-table min-w-[660px]">
              <thead role="rowgroup">
                <tr role="row">
                  <th role="columnheader" scope="col">
                    {daily ? "Day" : "Hour"}
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    Average
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    P95
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    Maximum
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    Within target
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    Early
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    Late
                  </th>
                  <th role="columnheader" scope="col" className="num">
                    Observations
                  </th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {points.toReversed().map((point) => (
                  <tr role="row" key={point.bucket}>
                    <td
                      role="cell"
                      data-label={daily ? "Day" : "Hour"}
                      className="whitespace-nowrap"
                    >
                      {format.format(Date.parse(point.bucket))}
                    </td>
                    <td role="cell" data-label="Average" className="num">
                      {minutes(point.avgDelaySeconds)}
                    </td>
                    <td role="cell" data-label="P95" className="num">
                      {minutes(point.p95DelaySeconds)}
                    </td>
                    <td role="cell" data-label="Maximum" className="num">
                      {minutes(point.maxDelaySeconds)}
                    </td>
                    <td role="cell" data-label="Within target" className="num">
                      {point.onTimePct.toFixed(1)}%
                    </td>
                    <td role="cell" data-label="Early" className="num">
                      {point.earlyCount.toLocaleString()}
                    </td>
                    <td role="cell" data-label="Late" className="num">
                      {point.lateCount.toLocaleString()}
                    </td>
                    <td role="cell" data-label="Observations" className="num">
                      {point.sampleCount.toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </div>
  );
}
