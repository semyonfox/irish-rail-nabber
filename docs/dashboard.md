# Dashboard

React 19 SPA. Built and served with [Vite+](https://viteplus.dev/) under `dashboard/`. nginx in front for prod, Cloudflare Tunnel terminates TLS.

## Routes

```
/                  LiveMap         public
/trip              MyTrip          public
/stations          Stations        public
/buses             Buses           public
/buses/stops       Buses           public
/buses/network     Buses           public
/buses/routes      BusRoutes       public
/buses/history     BusHistory      public
/buses/published   BusPublished    public
/buses/routes/:feedVersionId/:routeId
                   BusRouteDetail  public
/buses/routes/:feedVersionId/:routeId/journeys/:tripInstanceKey
                   BusJourneyDetail public
/buses/stops/:feedVersionId/:stopId
                   BusStopDetail   public
/login             LoginPage       public
/register          RegisterPage    public
/pricing           PricingPage     public
/history           History         protected (coffee/pro)
/account           AccountPage     protected (any signed-in user)
/analytics         Analytics       protected + paid (coffee/pro)
/insights          Insights        admin only
/chat              Chat Assistant   protected + paid (uses live tools)
```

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
│   ├── LiveMap.tsx          map + live rail stream
│   ├── Stations.tsx         station list + per-station board
│   ├── Buses.tsx            stop finder, live board + route delays
│   └── Analytics.tsx        paid: delay history, percentiles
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

“Stale rail data” appears in the rail map summary when any public rail feed passes its freshness limit. The summary details list the affected feeds and how long ago each last succeeded. The map keeps showing the data it has. Both the stream and its public GraphQL fallback include freshness in the overview, so visitors see the warning without an account. Successful empty polls keep a quiet overnight feed fresh.

My trip polls direct trains every 30 seconds. Saved trips stay in this browser. Opening `/` with a saved trip goes to `/trip`, where the first saved trip reverses from 13:00 Irish time. The Live link still opens the map.

The public bus page searches the active static GTFS snapshot and polls one GraphQL request each minute for the selected stop board, current vehicle positions, and route delay history over 6-, 24-, or 72-hour windows. The API serves cached database state while the collector alternates the upstream NTA TripUpdates and Vehicles operations within one shared request-per-minute budget. Vehicle dots use the latest accepted Vehicles snapshot; when that operation has no current positions, the stop search and static schedule remain available.

## Auth flow

On boot, `AuthProvider` loads the public Clerk key from `GET /auth/config`. Once Clerk resolves the browser session, it calls `GET /auth/session` to load the local plan role. Account provisioning or network failures appear as retryable errors with a sign-out escape instead of silently logging the user out. A keyed identity boundary clears the local user and URQL cache when the active Clerk user changes. Protected routes carry their path through the Clerk flow so a successful login returns to the requested page.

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

`vp build` fails when the first load, the MapLibre chunk or the other pages go over their size budget in `dashboard/vite.config.ts`. The budgets are minified kB, about 5% above the build of 24 December 2026. They replace Vite's single chunk limit, which had to be large enough for MapLibre. Raise a budget only when the extra JavaScript is intended.

### Vite dev proxy

`dashboard/vite.config.ts` proxies the API paths so local development remains same-origin:

```ts
server: {
  proxy: {
    "/graphql": "http://localhost:8001",
    "/live/rail": "http://localhost:8001",
    "/auth":    "http://localhost:8001",
    "/billing": "http://localhost:8001",
  },
},
```

## Production

The dashboard ships as a static bundle served by nginx (`dashboard/Dockerfile` builds with `vp build` and copies `dist/` into `nginx:alpine`). nginx proxies `/graphql`, `/live/rail`, `/auth`, `/billing` and browser-facing `/api/chat` to the `api` service on the Docker network. It rewrites `/api/chat` to `/chat` and serves the SPA for everything else. The container sits behind Cloudflare Tunnel. See [deployment.md](deployment.md).

## Related docs

- [api.md](api.md) — the endpoints the dashboard calls
- [auth-billing.md](auth-billing.md) — Clerk sessions, Polar billing and pricing pages
- [chatbot.md](chatbot.md) — the `/chat` route's design
- [buses.md](buses.md) — bus data sources and backend contract
- [deployment.md](deployment.md) — Docker, nginx config, tunnel
