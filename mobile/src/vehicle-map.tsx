import {
  Camera,
  GeoJSONSource,
  Layer,
  Map,
  Marker,
  type CameraRef,
  type ViewStateChangeEvent,
} from "@maplibre/maplibre-react-native";
import { useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import {
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
  type NativeSyntheticEvent,
} from "react-native";

import { Icon } from "./icons";
import {
  bounds,
  mapGroups,
  wholeNetwork,
  type VehicleMapProps,
} from "./map-data";
import { railLines, type Position } from "./rail-route";
import { fonts, usePalette } from "./theme";
import { Button, useReducedMotion } from "./ui";

export const credits = [
  ["OpenFreeMap", "https://openfreemap.org"],
  ["© OpenMapTiles", "https://www.openmaptiles.org"],
  ["© OpenStreetMap", "https://www.openstreetmap.org/copyright"],
] as const;

const trackSource = lineString(railLines);

function lineString(coordinates: Position[][]): GeoJSON.Feature {
  return {
    type: "Feature",
    properties: {},
    geometry: { type: "MultiLineString", coordinates },
  };
}

function pointCollection(
  points: { id: string; name?: string; position: Position }[],
): GeoJSON.FeatureCollection {
  return {
    type: "FeatureCollection",
    features: points.map(({ id, name, position }) => ({
      type: "Feature",
      properties: { id, name },
      geometry: { type: "Point", coordinates: position },
    })),
  };
}

export default function VehicleMap({
  points,
  mode,
  selected,
  onSelect,
  stations = [],
  selectedStation,
  onStation,
  route,
  target,
  covered,
}: VehicleMapProps) {
  const colours = usePalette();
  const reduced = useReducedMotion();
  const window = useWindowDimensions();
  const [size, setSize] = useState({
    width: window.width,
    height: window.height,
  });
  const [view, setView] = useState(() => {
    const [west, south, east, north] = bounds(wholeNetwork.positions);
    return { west, south, east, north, zoom: 6 };
  });
  const [attempt, setAttempt] = useState(0);
  const [unavailable, setUnavailable] = useState(false);
  const camera = useRef<CameraRef>(null);
  const selectedId = selected?.id;
  const groups = useMemo(
    () =>
      mapGroups(
        points.filter(({ id }) => id !== selectedId),
        {
          latitude: (view.south + view.north) / 2,
          longitude: (view.west + view.east) / 2,
          latitudeDelta: view.north - view.south,
          longitudeDelta: view.east - view.west,
          ...size,
        },
      ),
    [points, selectedId, view, size],
  );
  const stationSource = useMemo(
    () => pointCollection(stations.filter(({ id }) => id !== selectedStation)),
    [stations, selectedStation],
  );
  const chosenStation = stations.find(({ id }) => id === selectedStation);
  const routeSource = useMemo(
    () => ({
      lines: lineString(route?.lines ?? []),
      stops: pointCollection(
        (route?.stops ?? []).map((position, index) => ({
          id: `${index}`,
          position,
        })),
      ),
    }),
    [route],
  );
  const bus = mode === "bus";
  const fill = bus ? colours.bus : colours.brand;
  const ink = bus ? "#18120a" : colours.onBrand;
  const named = view.zoom >= 8;
  const padding = {
    top: covered.top + 24,
    bottom: covered.bottom + 24,
    left: 24,
    right: 24,
  };

  const move = useEffectEvent(() => {
    const { positions, zoom } = target;
    const duration = reduced ? 0 : 280;
    if (positions.length === 1)
      camera.current?.easeTo({
        center: positions[0],
        zoom: Math.max(view.zoom, zoom ?? 0),
        padding,
        duration,
      });
    else camera.current?.fitBounds(bounds(positions), { padding, duration });
  });
  const opened = useRef(target);
  useEffect(() => {
    if (opened.current === target) return;
    opened.current = target;
    move();
  }, [target]);

  function moved({ nativeEvent }: NativeSyntheticEvent<ViewStateChangeEvent>) {
    const [west, south, east, north] = nativeEvent.bounds;
    setView({ west, south, east, north, zoom: nativeEvent.zoom });
  }

  function pressStation({
    nativeEvent,
  }: NativeSyntheticEvent<{ features: GeoJSON.Feature[] }>) {
    const id: unknown = nativeEvent.features[0]?.properties?.id;
    if (typeof id === "string") onStation?.(id);
  }

  return (
    <View
      style={StyleSheet.absoluteFill}
      onLayout={({ nativeEvent }) => {
        const { width, height } = nativeEvent.layout;
        if (width && height) setSize({ width, height });
      }}
    >
      <Map
        key={attempt}
        style={StyleSheet.absoluteFill}
        mapStyle={`https://tiles.openfreemap.org/styles/${colours.dark ? "dark" : "positron"}`}
        androidView="texture"
        dragPan
        touchRotate={false}
        touchPitch={false}
        attribution={false}
        logo={false}
        compass={false}
        onRegionDidChange={moved}
        onDidFinishLoadingMap={() => setUnavailable(false)}
        onDidFailLoadingMap={() => setUnavailable(true)}
      >
        <Camera
          ref={camera}
          minZoom={4}
          maxZoom={18}
          maxBounds={[-11, 51, -5, 56]}
          initialViewState={{ bounds: bounds(target.positions), padding }}
        />
        {/* always mounted, a source added later would draw over the others */}
        {!bus ? (
          <>
            <GeoJSONSource id="track" data={trackSource}>
              <Layer
                id="track-line"
                type="line"
                layout={{ "line-cap": "round", "line-join": "round" }}
                paint={{
                  "line-color": colours.muted,
                  "line-width": 1.5,
                  "line-opacity": 0.55,
                }}
              />
            </GeoJSONSource>
            <GeoJSONSource id="route" data={routeSource.lines}>
              <Layer
                id="route-line"
                type="line"
                layout={{ "line-cap": "round", "line-join": "round" }}
                paint={{ "line-color": colours.brand, "line-width": 5 }}
              />
            </GeoJSONSource>
            <GeoJSONSource
              id="stations"
              data={stationSource}
              hitbox={{ top: 22, right: 22, bottom: 22, left: 22 }}
              onPress={pressStation}
            >
              <Layer
                id="station-dot"
                type="circle"
                minzoom={7.5}
                paint={{
                  "circle-radius": 4,
                  "circle-color": colours.card,
                  "circle-stroke-color": colours.secondary,
                  "circle-stroke-width": 1.5,
                }}
              />
              <Layer
                id="station-name"
                type="symbol"
                minzoom={9.5}
                layout={{
                  "text-field": ["get", "name"],
                  "text-font": ["Noto Sans Regular"],
                  "text-size": 12,
                  "text-anchor": "left",
                  "text-offset": [0.8, 0],
                  "text-optional": true,
                }}
                paint={{
                  "text-color": colours.ink,
                  "text-halo-color": colours.card,
                  "text-halo-width": 1.5,
                }}
              />
            </GeoJSONSource>
            <GeoJSONSource id="route-stops" data={routeSource.stops}>
              <Layer
                id="route-stop"
                type="circle"
                paint={{
                  "circle-radius": 4,
                  "circle-color": colours.card,
                  "circle-stroke-color": colours.brand,
                  "circle-stroke-width": 2,
                }}
              />
            </GeoJSONSource>
          </>
        ) : null}
        {chosenStation ? (
          <Marker
            key={`station:${chosenStation.id}`}
            id="chosen-station"
            style={styles.above}
            lngLat={chosenStation.position}
          >
            <View style={styles.hit}>
              <View
                style={[
                  styles.station,
                  { borderColor: colours.ink, backgroundColor: colours.card },
                ]}
              />
            </View>
          </Marker>
        ) : null}
        {groups.map(({ id, key, latitude, longitude, count, ...point }) => (
          <Marker
            key={key}
            id={key}
            lngLat={[longitude, latitude]}
            onPress={() => {
              if (count === 1) onSelect(id);
              else
                camera.current?.easeTo({
                  center: [longitude, latitude],
                  zoom: view.zoom + 1.5,
                  padding,
                  duration: reduced ? 0 : 240,
                });
            }}
          >
            <View
              accessible
              accessibilityRole="button"
              accessibilityLabel={
                count > 1 ? `${count} vehicles. Zoom in` : point.label
              }
              style={styles.hit}
            >
              <View
                style={[
                  styles.pin,
                  { backgroundColor: fill, borderColor: colours.card },
                  count > 1 && styles.cluster,
                ]}
              >
                {count > 1 ? (
                  <Text
                    maxFontSizeMultiplier={1.2}
                    style={{ color: ink, fontFamily: fonts.mono, fontSize: 13 }}
                  >
                    {count}
                  </Text>
                ) : (
                  <Icon name={bus ? "bus" : "train"} colour={ink} size={15} />
                )}
              </View>
              {named && count === 1 && point.caption ? (
                <View style={styles.caption}>
                  <Text
                    numberOfLines={1}
                    maxFontSizeMultiplier={1.3}
                    style={[
                      styles.captionText,
                      { color: colours.ink, backgroundColor: colours.card },
                    ]}
                  >
                    {point.caption}
                  </Text>
                </View>
              ) : null}
            </View>
          </Marker>
        ))}
        {selected ? (
          <Marker
            key={`selected:${selected.id}`}
            id="selected"
            style={styles.top}
            lngLat={[selected.longitude, selected.latitude]}
          >
            <View
              accessible
              accessibilityLabel={`${selected.label}, selected`}
              style={styles.hit}
            >
              <View
                style={[
                  styles.pin,
                  styles.selected,
                  { backgroundColor: fill, borderColor: colours.ink },
                ]}
              >
                <Icon name={bus ? "bus" : "train"} colour={ink} size={22} />
              </View>
            </View>
          </Marker>
        ) : null}
      </Map>
      {unavailable ? (
        <View style={[styles.retry, { top: covered.top + 12 }]}>
          <Button
            label="Street map unavailable. Retry"
            onPress={() => {
              setUnavailable(false);
              setAttempt((count) => count + 1);
            }}
          />
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  hit: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
    overflow: "visible",
  },
  pin: {
    width: 28,
    height: 28,
    borderRadius: 14,
    borderWidth: 2,
    alignItems: "center",
    justifyContent: "center",
  },
  cluster: { width: 34, height: 34, borderRadius: 17 },
  selected: { width: 44, height: 44, borderRadius: 22, borderWidth: 3 },
  station: { width: 18, height: 18, borderRadius: 9, borderWidth: 5 },
  caption: {
    position: "absolute",
    top: 38,
    left: -36,
    width: 116,
    alignItems: "center",
  },
  captionText: {
    borderRadius: 4,
    paddingHorizontal: 4,
    fontFamily: fonts.strong,
    fontSize: 11,
    lineHeight: 15,
  },
  above: { zIndex: 1 },
  top: { zIndex: 2 },
  retry: { position: "absolute", left: 12 },
});
