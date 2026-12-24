import { useMemo } from "react";

import type { MapPoint } from "../src/map-data";
import { MapPanel } from "../src/map-panel";
import { useApi } from "../src/session";
import { TrainJourney } from "../src/train-journey";
import { Notice, Screen } from "../src/ui";
import { useResource } from "../src/use-resource";

const trainId = (train: { trainCode: string; trainDate: string | null }) =>
  `${train.trainCode}:${train.trainDate ?? ""}`;

const statuses = new Map([
  ["R", "Running"],
  ["N", "Not started"],
  ["T", "Finished"],
]);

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
            id: trainId(train),
            latitude,
            longitude,
            label: `Train ${train.trainCode}`,
            detail: [
              train.trainType,
              statuses.get(train.trainStatus ?? "") ?? train.trainStatus,
              train.direction,
            ]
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
      pull={false}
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
        details={(id) => {
          const train = records?.find((record) => trainId(record) === id);
          return train ? (
            <TrainJourney
              key={id}
              trainCode={train.trainCode}
              trainDate={train.trainDate}
            />
          ) : null;
        }}
      />
      {live.data?.stale && !live.error ? (
        <Notice title="Train positions may be out of date" retry={live.refresh}>
          The Irish Rail position feed has stopped updating.
        </Notice>
      ) : null}
    </Screen>
  );
}
