export type Mode = "rail" | "bus";

export function stopPath(mode: Mode, id: string) {
  return `/stop/${mode}/${encodeURIComponent(id)}`;
}

export function servicePath(
  mode: Mode,
  id: string,
  {
    date,
    stop,
    to,
    route,
  }: { date?: string | null; stop?: string; to?: string; route?: string | null } = {},
) {
  const params = new URLSearchParams();
  if (date) params.set("date", date);
  if (stop) params.set("stop", stop);
  if (to) params.set("to", to);
  if (route) params.set("route", route);
  const search = params.toString();
  return `/live/${mode}/${encodeURIComponent(id)}${search ? `?${search}` : ""}`;
}

const moved: Record<string, string> = {
  "/stations": "/?find=",
  "/analytics": "/data?mode=rail&view=compare",
  "/history": "/data?mode=rail",
  "/insights": "/data?view=notices",
  "/buses": "/?mode=bus",
  "/buses/stops": "/?mode=bus&find=",
  "/buses/routes": "/?mode=bus&find=",
  "/buses/network": "/data?view=compare",
  "/buses/history": "/data",
  "/buses/published": "/data?view=nta",
};

export function movedTo(pathname: string, search: string, stopId?: string) {
  if (stopId) return stopPath("bus", stopId);
  const station = new URLSearchParams(search).get("station");
  if (pathname === "/stations" && station) return stopPath("rail", station);
  const [path, own] = (moved[pathname.replace(/\/+$/, "")] ?? "/").split("?");
  const params = new URLSearchParams(search);
  for (const [name, value] of new URLSearchParams(own)) params.set(name, value);
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}
