import { View } from "react-native";

import { useSavedStations, type SavedStation } from "./saved-stations";
import { useApi } from "./session";
import { Card, Copy, Field, Figures, Notice, Row, Skeleton } from "./ui";
import { useResource } from "./use-resource";

export function useStations(enabled = true) {
  const { stations } = useApi();
  return useResource(stations, { enabled, maxAge: 1_800_000 });
}

export function searchText(value: string) {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLocaleLowerCase("en-IE");
}

export function StationSearch({
  label = "Find a station",
  exclude,
  list,
  onSelect,
  search,
  setSearch,
}: {
  label?: string;
  exclude?: string;
  list: ReturnType<typeof useStations>;
  onSelect: (station: SavedStation) => void;
  search: string;
  setSearch: (search: string) => void;
}) {
  const eligible = (station: SavedStation) => station.stationCode !== exclude;
  const saved = useSavedStations().filter(eligible);
  const needle = searchText(search.trim());
  const matches = (list.data ?? [])
    .filter(eligible)
    .filter((station) =>
      searchText(`${station.stationDesc} ${station.stationCode}`).includes(
        needle,
      ),
    )
    .sort((a, b) => a.stationDesc.localeCompare(b.stationDesc, "en-IE"));
  const limit = 32;

  return (
    <>
      {saved.length > 0 ? (
        <View style={{ gap: 8 }}>
          <Copy variant="section" accessibilityRole="header">
            Saved
          </Copy>
          <Card>
            {saved.map((station, index) => (
              <Row
                key={station.stationCode}
                first={index === 0}
                onPress={() => onSelect(station)}
              >
                <Copy variant="label" style={{ flex: 1 }}>
                  {station.stationDesc}
                </Copy>
              </Row>
            ))}
          </Card>
        </View>
      ) : null}
      <Field
        label={label}
        value={search}
        onChangeText={setSearch}
        placeholder="Station name or code"
        returnKeyType="search"
      />
      {list.error ? (
        <Notice
          title={
            list.data ? "Showing the last station list" : "Stations unavailable"
          }
          darken
          retry={list.refresh}
        >
          {list.error}
        </Notice>
      ) : null}
      {list.kind === "loading" ? <Skeleton label="Loading stations" /> : null}
      {list.data && matches.length === 0 ? (
        <Notice
          title={needle ? "No matching stations" : "No stations available"}
          retry={needle ? undefined : list.refresh}
        >
          {needle
            ? "Try another station name or code."
            : "Refresh to check for updates."}
        </Notice>
      ) : null}
      {matches.length > 0 ? (
        <View style={{ gap: 8 }}>
          <Figures
            variant="small"
            tone="secondary"
            accessibilityLiveRegion="polite"
          >
            {matches.length > limit
              ? `Showing ${limit} of ${matches.length} stations. Search to narrow the list.`
              : `${matches.length} ${matches.length === 1 ? "station" : "stations"}`}
          </Figures>
          <Card>
            {matches.slice(0, limit).map((station, index) => (
              <Row
                key={station.stationCode}
                first={index === 0}
                onPress={() => onSelect(station)}
              >
                <Copy variant="label" style={{ flex: 1 }}>
                  {station.stationDesc}
                </Copy>
                <Figures variant="small" tone="secondary">
                  {station.stationCode}
                </Figures>
              </Row>
            ))}
          </Card>
        </View>
      ) : null}
    </>
  );
}
