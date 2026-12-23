import { useMemo } from "react";

import type { MapPoint } from "../src/map-data";
import { MapPanel } from "../src/map-panel";
import { useApi } from "../src/session";
import { Notice, Screen } from "../src/ui";
import { useResource } from "../src/use-resource";

export default function Live() {
  const { trains } = useApi();
  const live = useResource(trains, { interval: 45_000 });
  const records = live.data?.trains;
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

  return (
    <Screen
      title="Live trains"
      refresh={live.refresh}
      refreshing={live.refreshing}
    >
      <MapPanel
        points={points}
        mode="rail"
        caption={unmapped > 0 ? `${unmapped} without a position` : null}
        loading={live.kind === "loading"}
        error={live.error}
        empty={
          records?.length
            ? "No trains have reported a position."
            : "No train positions reported."
        }
        retry={live.refresh}
      />
      {live.data?.stale && !live.error ? (
        <Notice title="Train positions may be out of date" retry={live.refresh}>
          The Irish Rail position feed has stopped updating.
        </Notice>
      ) : null}
    </Screen>
  );
}
