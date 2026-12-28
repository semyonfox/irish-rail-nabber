import { useEffect, useRef, type RefObject } from "react";
import * as maplibregl from "maplibre-gl";
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";

import type { Theme } from "../theme";

export type SourceData = Parameters<maplibregl.GeoJSONSource["setData"]>[0];
export type FeatureProperties = Record<string, string | number | boolean | null>;
export type TransitFeature = Record<string, unknown>;

maplibregl.setWorkerUrl(maplibreWorkerUrl);

export interface TransitMapPalette {
  background: string;
  rasterOpacity: number;
  rasterSaturation: number;
  rasterContrast: number;
  rasterBrightnessMin: number;
  rasterBrightnessMax: number;
  ink: string;
  brand: string;
  bus: string;
  alert: string;
  track: string;
  casing: string;
  point: string;
  pointBorder: string;
  label: string;
  labelHalo: string;
}

const MAP_PALETTES = {
  light: {
    background: "#e9ebe6",
    rasterOpacity: 1,
    rasterSaturation: -0.9,
    rasterContrast: -0.25,
    rasterBrightnessMin: 0.3,
    rasterBrightnessMax: 0.98,
    ink: "#121814",
    brand: "#0b6b4d",
    bus: "#d88a05",
    alert: "#c2410c",
    track: "#8fa197",
    casing: "#ffffff",
    point: "#ffffff",
    pointBorder: "#56615b",
    label: "#3d4540",
    labelHalo: "#ffffff",
  },
  dark: {
    background: "#111713",
    rasterOpacity: 0.78,
    rasterSaturation: -1,
    rasterContrast: 0.08,
    rasterBrightnessMin: 0.03,
    rasterBrightnessMax: 0.34,
    ink: "#f2f0e9",
    brand: "#58c99b",
    bus: "#f0aa2a",
    alert: "#fb7a4a",
    track: "#71867a",
    casing: "#101512",
    point: "#e8ede9",
    pointBorder: "#718078",
    label: "#e5e9e5",
    labelHalo: "#101512",
  },
} as const satisfies Record<Theme, TransitMapPalette>;

export function transitMapPalette(theme: Theme): TransitMapPalette {
  return MAP_PALETTES[theme];
}

export function applyIrelandMapTheme(map: maplibregl.Map, theme: Theme) {
  const palette = transitMapPalette(theme);
  if (map.getLayer("paper-background")) {
    map.setPaintProperty("paper-background", "background-color", palette.background);
  }
  if (map.getLayer("osm")) {
    map.setPaintProperty("osm", "raster-opacity", palette.rasterOpacity);
    map.setPaintProperty("osm", "raster-saturation", palette.rasterSaturation);
    map.setPaintProperty("osm", "raster-contrast", palette.rasterContrast);
    map.setPaintProperty("osm", "raster-brightness-min", palette.rasterBrightnessMin);
    map.setPaintProperty("osm", "raster-brightness-max", palette.rasterBrightnessMax);
  }
}

const cameraOf = (map: maplibregl.Map) => ({
  center: map.getCenter(),
  zoom: map.getZoom(),
  bearing: map.getBearing(),
  pitch: map.getPitch(),
});
type Camera = ReturnType<typeof cameraOf>;

// trains and buses are separate maps, so the view carries over between them
let lastCamera: Camera | undefined;

const motionMs = () => (window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 250);

// how much of the map the search box and the open pocket cover on each side
function clearOfPanels(map: maplibregl.Map) {
  const edge = 28;
  // leaves room for the zoom buttons too
  const right = 72;
  const padding = { top: edge, right, bottom: edge, left: edge };
  const page = map.getContainer().closest(".map-page");
  if (!page) return padding;
  const frame = page.getBoundingClientRect();
  for (const panel of page.querySelectorAll(".map-controls, .pocket")) {
    const box = panel.getBoundingClientRect();
    if (box.width < frame.width / 2) {
      if (box.left - frame.left < frame.width / 2) padding.left = box.right - frame.left + edge;
      else padding.right = frame.right - box.left + right;
    } else if (panel.classList.contains("pocket")) {
      padding.bottom = frame.bottom - box.top + edge;
    } else {
      padding.top = box.bottom - frame.top + edge;
    }
  }
  return padding;
}

/**
 * Leaves the map alone when the selected place is already in view, and brings
 * it out from under the panels when it isn't. Clearing the selection puts the
 * map back, unless someone has moved it since.
 */
export function useMapFocus(
  mapRef: RefObject<maplibregl.Map | null>,
  ready: boolean,
  key: string | null,
  coordinates: [number, number][],
  { closer, zoom }: { closer: boolean; zoom: number },
) {
  const shownKey = useRef<string | null>(null);
  const before = useRef<Camera | null>(null);

  useEffect(() => {
    const map = mapRef.current;
    if (!ready || !map) return;
    const onMove = (event: { originalEvent?: unknown }) => {
      if (event.originalEvent) before.current = null;
    };
    map.on("movestart", onMove);
    return () => {
      map.off("movestart", onMove);
    };
  }, [mapRef, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!ready || !map || shownKey.current === key) return;
    if (!key) {
      shownKey.current = null;
      if (before.current) map.easeTo({ ...before.current, duration: motionMs() });
      before.current = null;
      return;
    }
    if (coordinates.length === 0) return;
    shownKey.current = key;

    const padding = clearOfPanels(map);
    const { clientWidth, clientHeight } = map.getContainer();
    const inView = coordinates.every((coordinate) => {
      const { x, y } = map.project(coordinate);
      return (
        x > padding.left &&
        x < clientWidth - padding.right &&
        y > padding.top &&
        y < clientHeight - padding.bottom
      );
    });
    if (inView && !closer) return;

    before.current ??= cameraOf(map);
    const bounds = new maplibregl.LngLatBounds(coordinates[0], coordinates[0]);
    for (const coordinate of coordinates.slice(1)) bounds.extend(coordinate);
    map.fitBounds(bounds, {
      padding,
      maxZoom: Math.max(map.getZoom(), closer ? zoom : 8),
      duration: motionMs(),
    });
  });
}

export function createIrelandMap(
  container: HTMLElement,
  theme: Theme,
  customAttribution?: string,
  { inline = false }: { inline?: boolean } = {},
) {
  const palette = transitMapPalette(theme);
  const narrow = window.matchMedia("(max-width: 900px)").matches;
  // two-finger pan only where the map sits in a scrolling page
  const scrolling = window.matchMedia("(pointer: coarse), (max-width: 900px)");
  const map = new maplibregl.Map({
    container,
    cooperativeGestures: inline && scrolling.matches,
    attributionControl: { compact: true, customAttribution },
    style: {
      version: 8,
      glyphs: "https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf",
      sources: {
        osm: {
          type: "raster",
          tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
          tileSize: 256,
          maxzoom: 19,
          attribution: "&copy; OpenStreetMap contributors",
        },
      },
      layers: [
        {
          id: "paper-background",
          type: "background",
          paint: { "background-color": palette.background },
        },
        {
          id: "osm",
          type: "raster",
          source: "osm",
          paint: {
            "raster-opacity": palette.rasterOpacity,
            "raster-saturation": palette.rasterSaturation,
            "raster-contrast": palette.rasterContrast,
            "raster-brightness-min": palette.rasterBrightnessMin,
            "raster-brightness-max": palette.rasterBrightnessMax,
          },
        },
      ],
    },
    center: [-7.5, 53.4],
    zoom: 7,
    bounds: narrow
      ? [
          [-10.8, 51.4],
          [-5.4, 55.5],
        ]
      : undefined,
    fitBoundsOptions: { padding: 16, maxZoom: 7 },
    maxBounds: [
      [-12, 50.5],
      [-4, 56],
    ],
  });
  if (!inline) {
    if (lastCamera) map.jumpTo(lastCamera);
    map.on("moveend", () => {
      lastCamera = cameraOf(map);
    });
    return map;
  }
  const syncGestures = () =>
    scrolling.matches ? map.cooperativeGestures.enable() : map.cooperativeGestures.disable();
  scrolling.addEventListener("change", syncGestures);
  map.once("remove", () => scrolling.removeEventListener("change", syncGestures));
  return map;
}

export function emptyCollection(): SourceData {
  return { type: "FeatureCollection", features: [] } as unknown as SourceData;
}

export function pointFeature(
  coordinates: [number, number],
  properties: FeatureProperties,
): TransitFeature {
  return {
    type: "Feature",
    geometry: { type: "Point", coordinates },
    properties,
  };
}

export function featureCollection(features: TransitFeature[]): SourceData {
  return { type: "FeatureCollection", features } as unknown as SourceData;
}

export function setSourceData(map: maplibregl.Map, id: string, data: SourceData) {
  const source = map.getSource(id) as maplibregl.GeoJSONSource | undefined;
  source?.setData(data);
}
