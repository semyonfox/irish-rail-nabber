import type { ReactNode } from "react";
import { ScrollView, StyleSheet, TextInput, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";

import type { LiveTrain, Station } from "./api";
import { Icon } from "./icons";
import { metres, positionOf } from "./rail-route";
import type { SavedStation } from "./saved-stations";
import { searchText, type useStations } from "./station-search";
import { fonts, usePalette } from "./theme";
import { Button, Card, Copy, Figures, Notice, Row, Skeleton } from "./ui";

const statuses = new Map([
  ["N", "Not started"],
  ["T", "Finished"],
]);

export function trainName(train: {
  trainCode: string;
  origin: string | null;
  destination: string | null;
  direction?: string | null;
}) {
  if (train.origin && train.destination)
    return `${train.origin} to ${train.destination}`;
  if (train.destination) return `To ${train.destination}`;
  return `Train ${train.trainCode}`;
}

const words = (value: string) =>
  searchText(value)
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean);

function has(wanted: string[], ...fields: (string | null)[]) {
  const text = words(fields.filter(Boolean).join(" "));
  return wanted.every((word) => text.some((item) => item.startsWith(word)));
}

// "galway to dublin" only finds trains going that way, and without the "to"
// it finds both directions
function matchesTrain(search: string, train: LiveTrain) {
  const { trainCode, origin, destination, direction, trainType } = train;
  const route = /^(?:from\s+)?(.*?)\s*\bto\b(.*)$/i.exec(search);
  if (route)
    return (
      has(words(route[1]), origin, trainCode) &&
      has(words(route[2]), destination ?? direction)
    );
  return has(
    words(search.replace(/^from\s+/i, "")),
    trainCode,
    origin,
    destination,
    direction,
    trainType,
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <View style={{ gap: 8 }}>
      <Copy variant="section" accessibilityRole="header">
        {title}
      </Copy>
      {children}
    </View>
  );
}

// tells apart trains on the same route, which is most of the DART
function nearest(stations: Station[] | undefined, train: LiveTrain) {
  const at = positionOf(train);
  if (!at || !stations) return null;
  let closest = 10_000;
  let name: string | null = null;
  for (const station of stations) {
    const position = positionOf(station);
    const distance = position ? metres(at, position) : Infinity;
    if (distance >= closest) continue;
    closest = distance;
    name = station.stationDesc;
  }
  return name && `near ${name}`;
}

const stationLimit = 6;
const trainLimit = 24;

export function TrainSearch({
  search,
  setSearch,
  trains,
  trainsError,
  onRetry,
  stations,
  saved,
  onTrain,
  onStation,
  onClose,
  footer,
}: {
  search: string;
  setSearch: (search: string) => void;
  trains?: LiveTrain[];
  trainsError?: string;
  onRetry: () => void;
  stations: ReturnType<typeof useStations>;
  saved: SavedStation[];
  onTrain: (train: LiveTrain) => void;
  onStation: (station: SavedStation) => void;
  onClose: () => void;
  footer?: string;
}) {
  const colours = usePalette();
  const needle = search.trim();
  const foundStations = needle
    ? (stations.data ?? [])
        .filter(({ stationDesc, stationCode }) =>
          has(words(needle), stationDesc, stationCode),
        )
        .sort((a, b) => a.stationDesc.localeCompare(b.stationDesc, "en-IE"))
    : saved;
  const foundTrains = (trains ?? [])
    .filter((train) => matchesTrain(needle, train))
    .sort((a, b) => trainName(a).localeCompare(trainName(b), "en-IE"));
  const near = (train: LiveTrain) =>
    positionOf(train) ? nearest(stations.data, train) : "not on the map";
  const nothing =
    !!needle &&
    !!stations.data &&
    !!trains &&
    !foundStations.length &&
    !foundTrains.length;

  return (
    <SafeAreaView
      edges={["top", "left", "right"]}
      style={[StyleSheet.absoluteFill, { backgroundColor: colours.paper }]}
    >
      <View style={styles.bar}>
        <Button label="Back to map" icon="back" onPress={onClose} />
        <TextInput
          autoFocus
          accessibilityLabel="Find your train"
          placeholder="Station, route or train code"
          value={search}
          onChangeText={setSearch}
          autoCapitalize="none"
          autoCorrect={false}
          returnKeyType="search"
          maxLength={60}
          placeholderTextColor={colours.muted}
          selectionColor={colours.brand}
          style={[
            styles.input,
            {
              color: colours.ink,
              borderColor: colours.brand,
              backgroundColor: colours.card,
            },
          ]}
        />
        {search ? (
          <Button
            label="Clear search"
            icon="close"
            onPress={() => setSearch("")}
          />
        ) : null}
      </View>
      <ScrollView
        style={{ flex: 1 }}
        contentContainerStyle={styles.results}
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="on-drag"
      >
        {!needle ? (
          <Copy tone="secondary">
            Pick the station you’re leaving from to see its next trains, or
            search a route like Galway to Dublin.
          </Copy>
        ) : null}
        {foundStations.length ? (
          <Group title={needle ? "Stations" : "Saved stations"}>
            <Card>
              {foundStations
                .slice(0, needle ? stationLimit : undefined)
                .map((station, index) => (
                  <Row
                    key={station.stationCode}
                    first={index === 0}
                    onPress={() => onStation(station)}
                  >
                    <View style={{ flex: 1 }}>
                      <Copy variant="label">{station.stationDesc}</Copy>
                      <Copy variant="small" tone="secondary">
                        Next trains
                      </Copy>
                    </View>
                  </Row>
                ))}
            </Card>
          </Group>
        ) : null}
        {needle && stations.error ? (
          <Notice title="Stations unavailable" darken retry={stations.refresh}>
            {stations.error}
          </Notice>
        ) : null}
        {needle && stations.kind === "loading" ? (
          <Skeleton label="Loading stations" />
        ) : null}
        {trainsError ? (
          <Notice
            title={
              trains ? "Showing the last train list" : "Trains unavailable"
            }
            darken
            retry={onRetry}
          >
            {trainsError}
          </Notice>
        ) : !trains ? (
          <Skeleton label="Loading trains" />
        ) : null}
        {foundTrains.length ? (
          <Group title={needle ? "Trains" : "Trains out now"}>
            <Card>
              {foundTrains.slice(0, trainLimit).map((train, index) => (
                <Row
                  key={`${train.trainCode}:${train.trainDate}`}
                  first={index === 0}
                  onPress={() => onTrain(train)}
                >
                  <Icon name="train" colour={colours.brand} />
                  <View style={{ flex: 1 }}>
                    <Copy variant="label">{trainName(train)}</Copy>
                    <Copy variant="small" tone="secondary">
                      {[
                        trainName(train) !== `Train ${train.trainCode}` &&
                          train.trainCode,
                        statuses.get(train.trainStatus ?? ""),
                        near(train),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </Copy>
                  </View>
                </Row>
              ))}
            </Card>
            {foundTrains.length > trainLimit ? (
              <Figures variant="small" tone="secondary">
                {`Showing ${trainLimit} of ${foundTrains.length}. Search to narrow the list.`}
              </Figures>
            ) : null}
          </Group>
        ) : null}
        {nothing ? (
          <Notice title={`Nothing matches “${needle}”`}>
            Only trains out now are listed here. Search the station you’re
            leaving from to see trains that haven’t set off.
          </Notice>
        ) : null}
        {!needle && footer ? (
          <Copy variant="small" tone="secondary">
            {footer}
          </Copy>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  bar: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  input: {
    flex: 1,
    minWidth: 0,
    minHeight: 50,
    paddingHorizontal: 14,
    borderWidth: 1,
    borderRadius: 25,
    fontFamily: fonts.body,
    fontSize: 16,
  },
  results: {
    width: "100%",
    maxWidth: 640,
    alignSelf: "center",
    paddingHorizontal: 16,
    paddingTop: 8,
    paddingBottom: 32,
    gap: 20,
  },
});
