import { useEffect, useEffectEvent, useRef, useState } from "react";
import * as L from "leaflet";
import "leaflet/dist/leaflet.css";
import "./vehicle-map.css";

import { paths } from "./icons";
import { bounds, mapGroups, type VehicleMapProps } from "./map-data";
import { railLines, type Position } from "./rail-route";
import { usePalette } from "./theme";

export const credits = [
  ["© OpenStreetMap", "https://www.openstreetmap.org/copyright"],
] as const;

const latLng = ([longitude, latitude]: Position): L.LatLngTuple => [
  latitude,
  longitude,
];

function pin(kind: string, content: string | number, caption?: string) {
  const element = document.createElement("div");
  const disc = element.appendChild(document.createElement("span"));
  if (typeof content === "number") disc.textContent = `${content}`;
  else
    disc.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${content}"/></svg>`;
  if (caption)
    element.appendChild(document.createElement("em")).textContent = caption;
  return L.divIcon({
    className: `traein-pin ${kind}`,
    html: element,
    iconSize: [44, 44],
    iconAnchor: [22, 22],
  });
}

export default function VehicleMap({
  points,
  mode,
  selected,
  onSelect,
  stations,
  selectedStation,
  onStation,
  route,
  target,
  covered,
}: VehicleMapProps) {
  const colours = usePalette();
  const glyph = paths[mode === "rail" ? "train" : "bus"];
  const node = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const under = useRef<L.LayerGroup | null>(null);
  const markerLayer = useRef<L.LayerGroup | null>(null);
  const tiles = useRef<L.TileLayer | null>(null);
  const [tilesUnavailable, setTilesUnavailable] = useState(false);

  const move = useEffectEvent(() => {
    const instance = map.current;
    if (!instance) return;
    const padding = {
      paddingTopLeft: [24, covered.top + 24] as L.PointTuple,
      paddingBottomRight: [24, covered.bottom + 24] as L.PointTuple,
    };
    const [west, south, east, north] = bounds(target.positions);
    instance.fitBounds(
      [
        [south, west],
        [north, east],
      ],
      {
        ...padding,
        animate: false,
        maxZoom:
          target.positions.length === 1
            ? Math.max(instance.getZoom() || 0, target.zoom ?? 0)
            : undefined,
      },
    );
  });

  useEffect(() => {
    if (!node.current) return;
    const instance = L.map(node.current, {
      attributionControl: false,
      zoomControl: false,
      zoomAnimation: false,
      fadeAnimation: false,
      markerZoomAnimation: false,
      inertia: false,
      minZoom: 5,
      zoomSnap: 0.5,
      maxZoom: 18,
    });
    map.current = instance;
    under.current = L.layerGroup().addTo(instance);
    markerLayer.current = L.layerGroup().addTo(instance);
    move();
    let loadedTiles = 0;
    tiles.current = L.tileLayer(
      "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      { maxNativeZoom: 19 },
    )
      .on("loading", () => {
        loadedTiles = 0;
      })
      .on("tileload", () => {
        loadedTiles += 1;
      })
      .on("load", () => setTilesUnavailable(loadedTiles === 0))
      .addTo(instance);
    const observer = new ResizeObserver(() =>
      instance.invalidateSize({ pan: false }),
    );
    observer.observe(node.current);
    return () => {
      observer.disconnect();
      instance.remove();
      map.current = null;
      under.current = null;
      markerLayer.current = null;
      tiles.current = null;
    };
  }, []);

  useEffect(() => move(), [target]);

  useEffect(() => {
    const instance = map.current;
    const layer = under.current;
    if (!instance || !layer) return;

    function draw() {
      if (!instance || !layer) return;
      layer.clearLayers();
      const line = { interactive: false };
      if (mode === "rail")
        L.polyline(
          railLines.map((piece) => piece.map(latLng)),
          { ...line, color: colours.muted, weight: 1.5, opacity: 0.55 },
        ).addTo(layer);
      if (route)
        L.polyline(
          route.lines.map((piece) => piece.map(latLng)),
          { ...line, color: colours.brand, weight: 5 },
        ).addTo(layer);
      if (instance.getZoom() >= 8.5)
        for (const { id, name, position } of stations ?? [])
          L.circleMarker(latLng(position), {
            radius: 4,
            weight: 1.5,
            color: colours.secondary,
            fillColor: colours.card,
            fillOpacity: 1,
          })
            .on("click", () => onStation?.(id))
            .bindTooltip(name)
            .addTo(layer);
      for (const position of route?.stops ?? [])
        L.circleMarker(latLng(position), {
          ...line,
          radius: 4,
          weight: 2,
          color: colours.brand,
          fillColor: colours.card,
          fillOpacity: 1,
        }).addTo(layer);
      const chosen = stations?.find(({ id }) => id === selectedStation);
      if (chosen)
        L.circleMarker(latLng(chosen.position), {
          ...line,
          radius: 7,
          weight: 5,
          color: colours.ink,
          fillColor: colours.card,
          fillOpacity: 1,
        }).addTo(layer);
    }
    draw();
    instance.on("zoomend", draw);
    return () => {
      instance.off("zoomend", draw);
    };
  }, [colours, mode, onStation, route, selectedStation, stations]);

  useEffect(() => {
    const instance = map.current;
    const layer = markerLayer.current;
    if (!instance || !layer) return;

    function draw() {
      if (!instance || !layer) return;
      const box = instance.getBounds();
      const centre = box.getCenter();
      const { x: width, y: height } = instance.getSize();
      layer.clearLayers();
      if (!width || !height) return;
      const named = instance.getZoom() >= 9;
      for (const { id, latitude, longitude, count, ...point } of mapGroups(
        points.filter((item) => item.id !== selected?.id),
        {
          latitude: centre.lat,
          longitude: centre.lng,
          latitudeDelta: box.getNorth() - box.getSouth(),
          longitudeDelta: box.getEast() - box.getWest(),
          width,
          height,
        },
      )) {
        const cluster = count > 1;
        const title = cluster ? `${count} vehicles. Zoom in` : point.label;
        const marker = L.marker([latitude, longitude], {
          title,
          alt: title,
          icon: cluster
            ? pin(`${mode} cluster`, count)
            : pin(mode, glyph, named ? point.caption : undefined),
        })
          .on("click", () => {
            if (!cluster) onSelect(id);
            else
              instance.setView([latitude, longitude], instance.getZoom() + 2, {
                animate: false,
              });
          })
          .addTo(layer);
        marker.getElement()?.setAttribute("aria-label", title);
      }
      if (selected)
        L.marker([selected.latitude, selected.longitude], {
          icon: pin(`${mode} selected`, glyph),
          interactive: false,
          zIndexOffset: 10_000,
        }).addTo(layer);
    }
    draw();
    instance.on("moveend resize", draw);
    return () => {
      instance.off("moveend resize", draw);
    };
  }, [glyph, mode, onSelect, points, selected]);

  return (
    <div className={colours.dark ? "traein-map dark" : "traein-map"}>
      <div
        className="traein-tiles"
        aria-label={mode === "rail" ? "Train positions" : "Bus positions"}
        role="region"
        ref={node}
        style={{ backgroundColor: colours.map }}
      />
      {tilesUnavailable ? (
        <button
          className="traein-map-retry"
          style={{ top: covered.top + 12 }}
          onClick={() => tiles.current?.redraw()}
        >
          Street map unavailable. Retry
        </button>
      ) : null}
    </div>
  );
}
