# Dashboard

React 19 SPA. Built and served with [Vite+](https://viteplus.dev/) under `dashboard/`. nginx in front for prod, Cloudflare Tunnel terminates TLS.

## Routes

```
/                              Live             public
/trip                          MyTrip           public
/data                          Data             public, longer histories need coffee/pro
/stop/:mode/:id                Stop             public, over the Live map, mode is rail or bus
/live/:mode/:id                Service          public, over the Live map, one running train or bus
/buses/routes/:feed/:route     BusRouteDetail   public
/buses/routes/:feed/:route/journeys/:journey
                               BusJourneyDetail public
/login                         LoginPage        public
/register                      RegisterPage     public
/pricing                       PricingPage      public
/account                       AccountPage      protected (any signed-in user)
/chat                          ChatAssistant    protected + paid (uses live tools)
```

The menu is Live, Trip and Data. Live is a full-page map of running trains or buses, with one search box for any stop, station, route, train or bus. Data holds route rankings, histories, notices and the published NTA figures.

Live stays mounted behind Stop and Service, which open in a `Pocket`: a small panel beside the map on desktop and a sheet along the bottom on phones. Both work for rail and bus, and their addresses open directly. The pocket shows the next five departures or the stops that matter, with the full list one tap away. The Departures button opens saved trips, saved stops and the departure finder in the same pocket at `/?departures=`. `/?mode=bus` shows the bus map.

`useMapFocus` in `components/transitMap.ts` leaves the map still when the selected place is already in view. Otherwise it moves the place clear of the panels, and closing the pocket puts the map back unless someone has moved it since. The view also carries over between trains, buses and other pages until a reload.

Older addresses such as `/stations?station=GALWY`, `/buses/stops/:feed/:stop` and `/analytics` redirect through `Moved` using the table in `utils/paths.ts`. nginx matches `/live/rail` exactly for the train stream, so `/live/rail/:id` still reaches the app.

`ProtectedRoute` redirects signed-out visitors to `/login`. Routes marked `requirePaid` accept only `coffee`, `pro`, and `admin` roles and send other signed-in users to `/pricing`. The API repeats the entitlement check on every paid resolver and chat request.

## Insights

Service alerts lists rail and NTA notices by date and category. Rail delay, disruption and
works notices can show average lateness during the measured window and in the two hours
before the notice's stated start. The display gives the measured end time or labels a
window capped at 24 hours. Averages cover all trains at the corridor stations. Every poll
of a train on a station board counts as one reading. If impact processing finds that a
notice was withdrawn or last seen before its stated start, the details say it was not seen after its start and no impact was measured.
Other rail notice categories are marked as not measured.

Delay stretches ranks directed stop pairs by net delay over the selected dates and Irish
departure hours. Time recovered offsets time added and only stretches with positive net
delay are ranked. The Delay added column shows the sum of increases separately. Map colours
divide each stretch's net delay by the number of days with data for that stretch and hour
band. Today counts as one day when partial data is available.

Bus rows combine timetable versions and show the median gain bucket and the percentage of
trips that gained at least two minutes of delay. Bus searches cover up to seven days
until query times on production data have been measured. Rail searches cover up to 31 days. Rail rows show the mean and standard deviation.
The rail view also ranks positive net delay picked up while stopped at stations.

## Layout

```
dashboard/src/
├── App.tsx                  Router root, AuthProvider, URQL Provider
├── main.tsx                 mount
├── auth/
│   ├── AuthProvider.tsx     maps Clerk session to /auth/session account state
│   ├── useAuth.ts           Clerk session + local account state
│   ├── LoginPage.tsx
│   ├── RegisterPage.tsx
│   └── ProtectedRoute.tsx
├── billing/
│   ├── PricingPage.tsx      plan cards, calls /billing/checkout
│   └── AccountPage.tsx      current plan, link to portal
├── pages/
│   ├── Live.tsx             map, search, Departures, and the pocket around Stop and Service
│   ├── Trip.tsx             two saved stops and the next departures
│   ├── Stop.tsx             one stop or station board, in the pocket
│   ├── Service.tsx          one running train or bus, in the pocket
│   ├── Data.tsx             rankings, histories, notices, NTA figures
│   └── Moved.tsx            redirects from older addresses
├── components/              shared UI primitives
├── graphql/
│   ├── client.ts            URQL client (credentials: 'include')
│   ├── queries.ts           graphql-tag documents
│   └── api.ts               typed fetch wrapper for /auth and /billing
├── utils/
└── index.css                Tailwind base
```

## Data layer

GraphQL queries go through URQL. The client is created once:

```ts
import { Client, cacheExchange, fetchExchange } from "urql";

export const client = new Client({
  url: import.meta.env.VITE_GRAPHQL_URL || "/graphql",
  exchanges: [cacheExchange, fetchExchange],
  fetchOptions: { credentials: "include" }, // Clerk cookie fallback
});
```

REST calls (auth, billing) use the typed wrapper in `graphql/api.ts`:

```ts
api.config()
api.session()
api.me()
api.checkout("coffee")
api.portal()
```

GraphQL and REST calls attach the current Clerk bearer token. Credentials remain enabled for Clerk's first-party `__session` cookie fallback.

The live rail map opens a same-origin `EventSource` to `/live/rail`. If the connection fails, the first snapshot takes more than 10 seconds, or 40 seconds pass without one, the map switches to the GraphQL overview query with a 60-second poll and retries the stream with backoff and jitter. Hidden tabs close the stream and suspend timed polling.

A notice under the search box says when train positions are out of date and when the last update came. The map keeps showing the data it has. Both the stream and its public GraphQL fallback include freshness in the overview, so visitors see the warning without an account. Successful empty polls keep a quiet overnight feed fresh.

My trip polls direct trains every 30 seconds. Saved trips stay in this browser and appear under Departures on Live. On `/trip` the first saved trip reverses from 13:00 Irish time.

The public bus pages search the active static GTFS snapshot and poll each minute for the selected stop board and current vehicle positions. Data reads route delay history over 6-, 24-, or 72-hour windows. The API serves cached database state while the collector alternates the upstream NTA TripUpdates and Vehicles operations within one shared request-per-minute budget. Vehicle dots use the latest accepted Vehicles snapshot; when that operation has no current positions, the stop search and static schedule remain available.

## Auth flow

On boot, `AuthProvider` loads the public Clerk key from `GET /auth/config`. Once Clerk resolves the browser session, it calls `GET /auth/session` to load the local plan role. Account provisioning or network failures appear as retryable errors with a sign-out escape instead of silently logging the user out. The page sits beside `ClerkProvider`, not inside it, so it stays mounted while Clerk loads. When someone signs in, signs out or switches account, the page remounts and the local user and URQL cache are cleared. Protected routes carry their path through the Clerk flow so a successful login returns to the requested page.

Clerk rotates its own short-lived session token. Explicit account refreshes request a fresh bearer token before reloading the local role. See [auth-billing.md](auth-billing.md#clerk-sessions).

## Dev workflow

The dashboard uses [Vite+](https://viteplus.dev/), wrapping pnpm, Vite, Vitest, and Oxlint behind one CLI. **Do not use pnpm directly** — let `vp` manage everything.

```bash
cd dashboard
vp install           # install deps
vp dev               # local dev server (proxies API routes to localhost:8001)
vp check             # format + lint + types
vp test              # unit tests
vp build             # production bundle
```

`vp build` fails when the first load, the MapLibre chunk or the other pages go over their size budget in `dashboard/vite.config.ts`. The budgets are minified kB, about 5% above the build of 24 December 2026. They replace Vite's single chunk limit, which had to be large enough for MapLibre. Raise a budget only when the extra JavaScript is intended. The build also fails when `index.html` and the scripts and styles it links go over 200 kB compressed, which is goal 5 in [goals.md](goals.md).

### Vite dev proxy

`dashboard/vite.config.ts` proxies `/graphql`, `/live/rail`, `/auth`, `/billing` and `/api/chat` so local development remains same-origin. It rewrites `/api/chat` to `/chat`.

The proxy uses port 8001, where the local compose file puts the API. An API started with [`cargo run`](api.md#building-and-running) listens on 8000 instead, so start the dashboard with `API_PORT=8000 vp dev`.

## Production

The dashboard ships as a static bundle served by nginx (`dashboard/Dockerfile` builds with `vp build` and copies `dist/` into `nginx:alpine`). nginx proxies `/graphql`, `/live/rail`, `/auth`, `/billing` and browser-facing `/api/chat` to the `api` service on the Docker network. It rewrites `/api/chat` to `/chat` and serves the SPA for everything else. The container sits behind Cloudflare Tunnel. See [deployment.md](deployment.md).

## Related docs

- [api.md](api.md) — the endpoints the dashboard calls
- [auth-billing.md](auth-billing.md) — Clerk sessions, Polar billing and pricing pages
- [chatbot.md](chatbot.md) — the `/chat` route's design
- [buses.md](buses.md) — bus data sources and backend contract
- [deployment.md](deployment.md) — Docker, nginx config, tunnel
