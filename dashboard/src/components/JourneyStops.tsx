import { Fragment } from "react";
import type { JourneyStop } from "../utils/journeyStops";
import { delayLabel, delayTone } from "../utils/format";
import "./journeyStops.css";

export default function JourneyStops({
  stops,
  all = stops,
  mine,
  to,
  position,
  bus = false,
  stale = false,
}: {
  stops: JourneyStop[];
  /** the full journey, when stops leaves some of it out */
  all?: JourneyStop[];
  mine?: string;
  to?: string;
  position?: JourneyStop;
  bus?: boolean;
  stale?: boolean;
}) {
  return (
    <ol className="timeline journey-stops" aria-label="Calling points">
      {stops.map((stop, index) => {
        const hidden = index ? all.indexOf(stop) - all.indexOf(stops[index - 1]) - 1 : 0;
        const point =
          mine && stop.code === mine
            ? "Your stop"
            : to && stop.code === to
              ? "Getting off"
              : undefined;
        const here = stop === position;
        const delay = stop.delay;
        return (
          <Fragment key={stop.sequence}>
            {hidden > 0 ? (
              <li className="stop-gap">
                <span className="tl-rail" />
                {hidden} {hidden === 1 ? "stop" : "stops"} between
              </li>
            ) : null}
            <li data-point={point} aria-current={here && !bus ? "location" : undefined}>
              <span className="tl-rail" data-done={stop.label !== "Expected"} data-next={here}>
                <span className="tl-dot" />
              </span>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  {point && <span className="stop-point">{point}</span>}
                  <strong className="text-[15px]">{stop.name}</strong>
                  {here && (
                    <span className="text-xs font-semibold text-brand">
                      {bus ? "Next estimate" : "Last report"}
                    </span>
                  )}
                </div>
                <p className="mt-1 flex flex-wrap gap-x-3 text-[13px] tabular-nums">
                  {stop.scheduled && <span className="text-muted">Scheduled {stop.scheduled}</span>}
                  {stop.skipped ? (
                    <strong className="text-bad">Skipped</strong>
                  ) : (
                    stop.time && (
                      <span className="font-semibold">
                        {stop.label} {stop.time}
                      </span>
                    )
                  )}
                </p>
                {delay !== null && (
                  <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
                    <span
                      className="tone-block px-2 py-0.5 font-semibold"
                      data-tone={stale || (bus && !delay) ? "neutral" : delayTone(delay)}
                    >
                      {delay === 0 && (stale || bus) ? "No delay reported" : delayLabel(delay)}
                    </span>
                    {stop.change && <span>{stop.change}</span>}
                  </p>
                )}
                {stop.note && <p className="mt-1 text-xs text-muted">{stop.note}</p>}
              </div>
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}
