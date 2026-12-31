# Traein mobile

The Expo app uses the same GraphQL and Clerk-backed account API as the dashboard.

## Run on Android

The native map uses MapLibre, which Expo Go does not include, so the app needs its own build. You need the Android SDK and JDK 17. Newer JDKs may not work with the Gradle version React Native uses.

From the repository root:

```sh
cd mobile
pnpm install
cp .env.example .env.local
JAVA_HOME=/path/to/jdk-17 pnpm expo run:android
```

This builds a debug app, installs it on a connected phone or emulator and starts Metro. After that, `pnpm start` is enough unless native packages or `app.json` change. The `android/` folder is generated and not committed.

For an APK that runs without Metro:

```sh
CI=1 pnpm expo prebuild --platform android --no-install
cd android
JAVA_HOME=/path/to/jdk-17 ./gradlew :app:assembleRelease -PreactNativeArchitectures=arm64-v8a
```

The file lands in `android/app/build/outputs/apk/release`. It is signed with the public debug key, so use it for testing only. Phones need `arm64-v8a` and most emulators need `x86_64`.

The basemap comes from [OpenFreeMap](https://openfreemap.org), which needs no key and allows use in public apps, with no uptime guarantee. The credits on the map are a licence condition, so keep them visible.

The track drawn on the map comes from `src/rail-lines.gen.json`, a smaller copy of the dashboard's rail geometry. Run `node scripts/build-rail-lines.mjs` from `mobile/` after that geometry changes. It also reads the station list in `network_graphs/`, which Git ignores, so run it in a checkout that has one.

- `EXPO_PUBLIC_API_URL` defaults to `https://traein.semyon.ie`. For a local API, use an address the phone can reach.
- `EXPO_PUBLIC_ENABLE_ACCOUNT` turns the Account tab on when set to `true`. It is off by default. Once an allowlist is set, the API rejects Clerk tokens without an allowed `azp` claim, as Clerk's own backend SDK does, and nobody has checked what a native session token carries yet. Sign in on a device and decode a token first. If it has an `azp`, add that value to `CLERK_AUTHORIZED_PARTIES`. If it has none, native sign-in needs a different design, because accepting a missing `azp` is the gap Clerk closed in July 2026.
- `EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY` is only read when the account flag is on, and is optional for public transport data. Set it to the publishable key for the API’s Clerk instance and enable email code sign-in for existing accounts. The app stores the native Clerk session in SecureStore and sends its bearer token to `/auth/me` and GraphQL. Before turning the flag on, check that the API accepts native sessions. Registration, other sign-in methods and billing are handled by the dashboard.

For browser development use `pnpm start --web`. Leaflet provides the web map. A browser on a different origin needs an API that allows that origin via CORS.

## Delay alerts

Android only for now. The app gets its own Firebase token and Traein's server sends straight to Firebase, so there is no push service in between and no Expo account involved.

The build needs the Firebase app file for `ie.semyon.traein`, saved as `mobile/google-services.json`. `app.config.js` picks it up when it exists and Git ignores it. Without it a saved trip says alerts are not available in the app yet, and everything else works. The file changes the native build, so adding it needs a new APK.

The server needs a Firebase service account key. [Trip alerts](../docs/trip-alerts.md) covers that side.

## Builds and over-the-air updates

Builds and JS updates go through EAS. Store builds come from `eas build`. Changes that only touch JS, styles or assets ship as updates with no store review.

One-time setup, with an Expo account that owns the project:

```sh
pnpm dlx eas-cli login
pnpm dlx eas-cli init
pnpm dlx eas-cli update:configure
```

`init` writes the project id into `app.json`, and `update:configure` adds the update URL.

Each build profile in `eas.json` maps to a channel of the same name. `preview` is an internal build for testers and `production` goes to the stores.

```sh
pnpm dlx eas-cli build --profile preview --platform all
pnpm dlx eas-cli build --profile production --platform all
```

Publishing an update needs the [environment](https://docs.expo.dev/eas/environment-variables/usage/#using-environment-variables-with-expo-update) the build used. The update takes its `EXPO_PUBLIC_` values from there and ignores your local `.env` files.

```sh
pnpm run update:preview --environment preview          # every preview install
pnpm run update:production --environment production    # 10% of production installs
pnpm dlx eas-cli update:edit         # raise the rollout percentage
pnpm dlx eas-cli update:republish    # roll back to an earlier update
```

The runtime version uses the fingerprint policy. A change to native code or config gives a new runtime, so an update can never reach a binary it doesn't match. Those changes need a new build. The app checks for an update on launch, starts from the cached bundle without waiting, and applies the new one on the next launch.

## Checks

```sh
pnpm tsc --noEmit
pnpm expo lint
pnpm expo export --platform web --max-workers 1
```
