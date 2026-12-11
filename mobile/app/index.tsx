import { useMemo } from "react";

import { feedCaption, railFeed, updatedLine } from "../src/api";
import type { MapPoint } from "../src/map-data";
import { MapPanel } from "../src/map-panel";
import { useApi } from "../src/session";
import { Notice, Screen } from "../src/ui";
import { useResource } from "../src/use-resource";

export default function Live() {
  const { trains } = useApi();
  const live = useResource(trains, { interval: 45_000 });
  const records = live.data?.trains;
  const positions = railFeed(live.data?.feeds, "getCurrentTrainsXML");
  const points = useMemo(
    () =>
      (records ?? []).flatMap<MapPoint>((train) => {
        const { latitude, longitude } = train;
        if (
          latitude == null ||
          longitude == null ||
          (latitude === 0 && longitude === 0)
        )
          return [];
        return [
          {
            id: `${train.trainCode}:${train.trainDate ?? ""}`,
            latitude,
            longitude,
            label: `Train ${train.trainCode}`,
            detail: [train.trainType, train.trainStatus, train.direction]
              .filter(Boolean)
              .join(" · "),
          },
        ];
      }),
    [records],
  );
  const unmapped = (records?.length ?? 0) - points.length;
  const caption = [
    feedCaption(positions),
    unmapped > 0 ? `${unmapped} without a position` : null,
  ]
    .filter((part) => part != null)
    .join(" · ");

  return (
    <Screen
      title="Live trains"
      refresh={live.refresh}
      refreshing={live.refreshing}
    >
      <MapPanel
        points={points}
        mode="rail"
        caption={caption || null}
        loading={live.kind === "loading"}
        error={live.error ? updatedLine(live.error, live.updatedAt) : undefined}
        offline={live.offline}
        empty={
          records?.length
            ? "No trains have reported a position."
            : "No train positions reported."
        }
        retry={live.refresh}
      />
      {live.data && !live.error && positions?.stale ? (
        <Notice title="Train positions may be out of date" retry={live.refresh}>
          {positions.lastSuccessAt
            ? "The rail position feed has stopped updating. These positions may be old."
            : "The rail position feed has not reported a successful update."}
        </Notice>
      ) : null}
    </Screen>
  );
}
