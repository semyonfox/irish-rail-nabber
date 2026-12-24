import {
  Camera,
  Map,
  Marker,
  type CameraRef,
  type ViewStateChangeEvent,
} from "@maplibre/maplibre-react-native";
import { useMemo, useRef, useState } from "react";
import {
  Linking,
  StyleSheet,
  Text,
  View,
  type NativeSyntheticEvent,
} from "react-native";

import { ireland, mapGroups, type VehicleMapProps } from "./map-data";
import { fonts, usePalette } from "./theme";
import { Button, Copy, useReducedMotion } from "./ui";

const credits = [
  ["OpenFreeMap", "https://openfreemap.org"],
  ["© OpenMapTiles", "https://www.openmaptiles.org"],
  ["© OpenStreetMap", "https://www.openstreetmap.org/copyright"],
] as const;

export default function VehicleMap({
  points,
  mode,
  onSelect,
}: VehicleMapProps) {
  const colours = usePalette();
  const reduced = useReducedMotion();
  const [view, setView] = useState({ ...ireland, zoom: 5 });
  const [attempt, setAttempt] = useState(0);
  const [unavailable, setUnavailable] = useState(false);
  const camera = useRef<CameraRef>(null);
  const groups = useMemo(() => mapGroups(points, view), [points, view]);
  const fill = mode === "bus" ? colours.bus : colours.brand;
  const ink = mode === "bus" ? "#18120a" : colours.onBrand;

  function moved({ nativeEvent }: NativeSyntheticEvent<ViewStateChangeEvent>) {
    const [west, south, east, north] = nativeEvent.bounds;
    setView({
      latitude: (south + north) / 2,
      longitude: (west + east) / 2,
      latitudeDelta: north - south,
      longitudeDelta: east - west,
      zoom: nativeEvent.zoom,
    });
  }

  return (
    <View style={StyleSheet.absoluteFill}>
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
          initialViewState={{
            bounds: [
              ireland.longitude - ireland.longitudeDelta / 2,
              ireland.latitude - ireland.latitudeDelta / 2,
              ireland.longitude + ireland.longitudeDelta / 2,
              ireland.latitude + ireland.latitudeDelta / 2,
            ],
          }}
        />
        {groups.map(({ id, key, latitude, longitude, count, label }) => (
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
                  duration: reduced ? 0 : 240,
                });
            }}
          >
            <View
              accessible
              accessibilityRole="button"
              accessibilityLabel={
                count > 1 ? `${count} vehicles. Zoom in` : label
              }
              style={styles.hit}
            >
              <View
                style={[
                  styles.dot,
                  { backgroundColor: fill, borderColor: colours.card },
                  count > 1 && styles.cluster,
                ]}
              >
                {count > 1 ? (
                  <Text
                    maxFontSizeMultiplier={1.2}
                    style={{ color: ink, fontFamily: fonts.mono, fontSize: 12 }}
                  >
                    {count}
                  </Text>
                ) : null}
              </View>
            </View>
          </Marker>
        ))}
      </Map>
      {unavailable ? (
        <View style={styles.retry}>
          <Button
            label="Street map unavailable. Retry"
            onPress={() => {
              setUnavailable(false);
              setAttempt((count) => count + 1);
            }}
          />
        </View>
      ) : null}
      <View style={[styles.credits, { backgroundColor: colours.card }]}>
        {credits.map(([name, url]) => (
          <Copy
            key={name}
            accessibilityRole="link"
            onPress={() => void Linking.openURL(url)}
            maxFontSizeMultiplier={1.3}
            style={styles.credit}
          >
            {name}
          </Copy>
        ))}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  hit: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
  },
  dot: { width: 14, height: 14, borderRadius: 14, borderWidth: 2 },
  cluster: {
    width: 30,
    height: 30,
    borderRadius: 15,
    alignItems: "center",
    justifyContent: "center",
  },
  retry: { position: "absolute", left: 10, top: 10 },
  credits: {
    position: "absolute",
    right: 0,
    bottom: 0,
    flexDirection: "row",
    flexWrap: "wrap",
    columnGap: 6,
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderTopLeftRadius: 6,
  },
  credit: { fontSize: 11, lineHeight: 16 },
});
