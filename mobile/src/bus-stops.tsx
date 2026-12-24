import { useCallback, useEffect, useState } from "react";
import { Linking, View } from "react-native";

import type { BusStop } from "./api";
import { useApi } from "./session";
import { usePalette } from "./theme";
import {
  Button,
  Card,
  Copy,
  Field,
  Figures,
  Notice,
  Row,
  Skeleton,
} from "./ui";
import { useResource } from "./use-resource";

type Stop = Pick<BusStop, "stopId" | "stopCode" | "stopName">;

export const stopName = (stop: Stop) =>
  stop.stopName || stop.stopCode || stop.stopId;

export function stopLabel(stop: Stop) {
  return stop.stopName
    ? `${stop.stopName} · ${stop.stopCode || stop.stopId}`
    : stopName(stop);
}

export function BusRoute({ route }: { route: string }) {
  const colours = usePalette();
  return (
    <View
      style={{
        alignSelf: "flex-start",
        maxWidth: "100%",
        backgroundColor: colours.busSoft,
        borderRadius: 4,
        paddingHorizontal: 6,
      }}
    >
      <Figures variant="small" tone="busDeep">
        {route}
      </Figures>
    </View>
  );
}

export function BusAttribution() {
  return (
    <View style={{ flexDirection: "row", flexWrap: "wrap", columnGap: 8 }}>
      <Button
        label="NTA bus data"
        onPress={() =>
          void Linking.openURL("https://data.gov.ie/dataset/nta-gtfs")
        }
      />
      <Button
        label="CC BY 4.0"
        onPress={() =>
          void Linking.openURL("https://creativecommons.org/licenses/by/4.0/")
        }
      />
    </View>
  );
}

function StopResults({
  search,
  exclude,
  onSelect,
}: {
  search: string;
  exclude?: string;
  onSelect: (stop: BusStop) => void;
}) {
  const api = useApi();
  const load = useCallback(
    (signal: AbortSignal) => api.busStops(search, signal),
    [api, search],
  );
  const stops = useResource(load, { maxAge: 300_000 });
  const matches = stops.data?.filter((stop) => stop.stopId !== exclude);
  return (
    <>
      {stops.error ? (
        <Notice title="Stop search unavailable" darken retry={stops.refresh}>
          {stops.error}
        </Notice>
      ) : null}
      {stops.kind === "loading" ? <Skeleton label="Finding stops" /> : null}
      {matches?.length === 0 ? (
        <Notice title="No matching stops">
          Try a different stop name or number.
        </Notice>
      ) : null}
      {matches?.length ? (
        <Card>
          {matches.map((stop, index) => (
            <Row
              key={stop.stopId}
              label={stopLabel(stop)}
              first={index === 0}
              onPress={() => onSelect(stop)}
            >
              <Copy variant="label" style={{ flex: 1 }}>
                {stopName(stop)}
              </Copy>
              {stop.stopName ? (
                <Figures
                  variant="small"
                  tone="secondary"
                  style={{ maxWidth: "42%" }}
                >
                  {stop.stopCode || stop.stopId}
                </Figures>
              ) : null}
            </Row>
          ))}
        </Card>
      ) : null}
    </>
  );
}

export function BusStopSearch({
  search,
  setSearch,
  onSelect,
  label = "Find a stop",
  exclude,
}: {
  search: string;
  setSearch: (search: string) => void;
  onSelect: (stop: BusStop) => void;
  label?: string;
  exclude?: string;
}) {
  const needle = search.trim();
  const [settled, setSettled] = useState(needle);

  useEffect(() => {
    const timer = setTimeout(() => setSettled(needle), 450);
    return () => clearTimeout(timer);
  }, [needle]);

  return (
    <>
      <Field
        label={label}
        placeholder="Stop name or number"
        value={search}
        onChangeText={setSearch}
        maxLength={100}
        returnKeyType="search"
      />
      {needle.length < 2 ? (
        <Copy variant="small" tone="secondary">
          Enter at least two characters.
        </Copy>
      ) : settled !== needle ? (
        <Skeleton label="Finding stops" />
      ) : (
        <StopResults exclude={exclude} search={settled} onSelect={onSelect} />
      )}
      <BusAttribution />
    </>
  );
}
