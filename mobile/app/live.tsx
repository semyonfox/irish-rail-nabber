import { useMemo, useState } from "react";
import { View } from "react-native";

import type { MapPoint } from "../src/map-data";
import { MapPanel } from "../src/map-panel";
import { useApi } from "../src/session";
import { searchText } from "../src/station-search";
import { TrainJourney } from "../src/train-journey";
import {
  Button,
  Card,
  Copy,
  Field,
  Figures,
  Notice,
  Row,
  Screen,
  useBack,
} from "../src/ui";
import { useResource } from "../src/use-resource";

const trainId = (train: { trainCode: string; trainDate: string | null }) =>
  `${train.trainCode}:${train.trainDate ?? ""}`;

const statuses = new Map([
  ["R", "Running"],
  ["N", "Not started"],
  ["T", "Finished"],
]);

type Train = { trainCode: string; trainDate: string | null };

function TrainScreen({ train, onBack }: { train: Train; onBack: () => void }) {
  useBack(onBack);
  return (
    <Screen title="Live trains">
      <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
        <Copy variant="section" accessibilityRole="header" style={{ flex: 1 }}>
          Train {train.trainCode}
        </Copy>
        <Button label="Back to live trains" onPress={onBack} />
      </View>
      <TrainJourney trainCode={train.trainCode} trainDate={train.trainDate} />
    </Screen>
  );
}

const limit = 32;

export default function Live() {
  const [search, setSearch] = useState("");
  const [opened, setOpened] = useState<Train>();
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
  const mapped = new Set(points.map(({ id }) => id));
  const needle = searchText(search.trim());
  const matches = (records ?? []).filter((train) =>
    searchText(
      `${train.trainCode} ${train.direction ?? ""} ${train.trainType ?? ""}`,
    ).includes(needle),
  );
  const late = live.data?.delays.filter((delay) => delay > 5).length;
  const severe = live.data?.delays.filter((delay) => delay >= 15).length;

  if (opened)
    return <TrainScreen train={opened} onBack={() => setOpened(undefined)} />;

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
      {live.data ? (
        <Copy>
          {`${late} late by more than 5 min, ${severe} of them by 15 min or more, on boards for the next 45 minutes.`}
        </Copy>
      ) : null}
      {records?.length ? (
        <View style={{ gap: 8 }}>
          <Field
            label="Find a train"
            value={search}
            onChangeText={setSearch}
            placeholder="Train code or direction"
            returnKeyType="search"
          />
          <Figures
            variant="small"
            tone="secondary"
            accessibilityLiveRegion="polite"
          >
            {matches.length > limit
              ? `Showing ${limit} of ${matches.length} trains. Search to narrow the list.`
              : matches.length
                ? `${matches.length} ${matches.length === 1 ? "train" : "trains"}`
                : "No trains match. Try a different search."}
          </Figures>
          {matches.length ? (
            <Card>
              {matches.slice(0, limit).map((train, index) => (
                <Row
                  key={trainId(train)}
                  first={index === 0}
                  onPress={() => setOpened(train)}
                >
                  <View style={{ flex: 1 }}>
                    <Copy variant="label">Train {train.trainCode}</Copy>
                    <Copy variant="small" tone="secondary">
                      {[
                        train.direction || train.trainType,
                        !mapped.has(trainId(train)) && "Not on the map",
                      ]
                        .filter(Boolean)
                        .join(" · ") || "Route unavailable"}
                    </Copy>
                  </View>
                </Row>
              ))}
            </Card>
          ) : null}
        </View>
      ) : null}
    </Screen>
  );
}
