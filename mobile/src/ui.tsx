import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  AccessibilityInfo,
  Animated,
  AppState,
  BackHandler,
  Easing,
  FlatList,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
  type AppStateStatus,
  type PressableProps,
  type TextInputProps,
  type TextProps,
  type ViewStyle,
} from "react-native";
import { useFocusEffect } from "expo-router";
import { SafeAreaView } from "react-native-safe-area-context";

import { pollingPaused, readAppPhase } from "./app-phase";
import { Icon } from "./icons";
import { fonts, usePalette } from "./theme";

const styles = StyleSheet.create({
  scroll: { flex: 1 },
  content: {
    width: "100%",
    maxWidth: 640,
    alignSelf: "center",
    padding: 20,
    paddingTop: 16,
    paddingBottom: 24,
    gap: 20,
  },
  listContent: { gap: 0 },
  listHeader: { gap: 20 },
  listHeaderSpaced: { gap: 20, marginBottom: 20 },
  listFooter: { marginTop: 20 },
  heading: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 12,
  },
  headingCopy: { flex: 1, gap: 2 },
  label: { fontSize: 15, fontFamily: fonts.strong, lineHeight: 21 },
  body: { fontSize: 16, lineHeight: 24 },
  small: { fontSize: 14, lineHeight: 20 },
  title: { fontFamily: fonts.display, fontSize: 47, lineHeight: 51 },
  section: { fontFamily: fonts.strong, fontSize: 19, lineHeight: 25 },
  mono: { fontFamily: fonts.mono, fontVariant: ["tabular-nums"] },
  button: {
    minWidth: 44,
    minHeight: 44,
    paddingHorizontal: 12,
    paddingVertical: 8,
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 8,
    borderWidth: 1,
  },
  iconButton: { width: 44, paddingHorizontal: 0 },
  input: {
    minHeight: 50,
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderWidth: 1,
    borderRadius: 8,
    fontFamily: fonts.body,
    fontSize: 16,
    flex: 1,
  },
  card: { overflow: "hidden", borderWidth: 1, borderRadius: 14 },
  notice: {
    padding: 14,
    gap: 8,
    borderRadius: 10,
    borderWidth: 1,
    alignItems: "flex-start",
  },
  row: {
    minHeight: 55,
    paddingHorizontal: 13,
    paddingVertical: 10,
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
  },
});

type CopyProps = TextProps & {
  variant?: "title" | "section" | "body" | "small" | "label";
  tone?: keyof Omit<ReturnType<typeof usePalette>, "dark">;
};

export function Copy({
  variant = "body",
  tone = "ink",
  style,
  ...props
}: CopyProps) {
  const colours = usePalette();
  return (
    <Text
      {...props}
      style={[
        { color: colours[tone], fontFamily: fonts.body },
        styles[variant],
        style,
      ]}
    />
  );
}

export function Figures(props: CopyProps) {
  return <Copy {...props} style={[styles.mono, props.style]} />;
}

type ButtonProps = {
  label: string;
  onPress: NonNullable<PressableProps["onPress"]>;
  selected?: boolean;
  primary?: boolean;
  busy?: boolean;
  disabled?: boolean;
  icon?: "refresh" | "close";
};

export function Button({
  label,
  onPress,
  selected,
  primary,
  busy,
  disabled,
  icon,
}: ButtonProps) {
  const colours = usePalette();
  const [focused, setFocused] = useState(false);
  const colour = primary ? colours.onBrand : colours.brand;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityState={{ selected, busy, disabled: busy || disabled }}
      disabled={busy || disabled}
      onPress={onPress}
      onFocus={() => setFocused(true)}
      onBlur={() => setFocused(false)}
      style={({ pressed }) => [
        styles.button,
        icon && styles.iconButton,
        {
          backgroundColor: primary
            ? colours.brand
            : selected || pressed
              ? colours.brandSoft
              : colours.card,
          borderColor:
            focused || selected || primary ? colours.brand : colours.lineStrong,
          opacity: busy || disabled || (primary && pressed) ? 0.7 : 1,
        },
      ]}
    >
      {icon ? (
        <Icon name={icon} colour={colour} />
      ) : (
        <Copy variant="label" style={{ color: colour }}>
          {label}
        </Copy>
      )}
    </Pressable>
  );
}

const scrollExtras = {
  keyboardShouldPersistTaps: "handled" as const,
  keyboardDismissMode: "on-drag" as const,
  automaticallyAdjustKeyboardInsets: true,
};

function useRefreshControl(
  refresh: (() => Promise<void>) | undefined,
  refreshing: boolean,
) {
  const colours = usePalette();
  if (!refresh || Platform.OS === "web") return undefined;
  return (
    <RefreshControl
      refreshing={refreshing}
      onRefresh={() => void refresh()}
      tintColor={colours.brand}
      colors={[colours.brand]}
    />
  );
}

export function ScreenFrame({ children }: { children: ReactNode }) {
  const colours = usePalette();
  return (
    <SafeAreaView
      edges={["top", "left", "right"]}
      style={[styles.scroll, { backgroundColor: colours.paper }]}
    >
      {children}
    </SafeAreaView>
  );
}

export function ScreenHeading({
  title,
  refresh,
  refreshing = false,
}: {
  title: string;
  refresh?: () => Promise<void>;
  refreshing?: boolean;
}) {
  return (
    <View style={styles.heading}>
      <View style={styles.headingCopy}>
        <Copy variant="label" tone={title === "Buses" ? "busDeep" : "brand"}>
          Traein
        </Copy>
        <Copy variant="title" accessibilityRole="header">
          {title}
        </Copy>
      </View>
      {refresh ? (
        <Button
          label="Refresh"
          icon="refresh"
          onPress={refresh}
          busy={refreshing}
        />
      ) : null}
    </View>
  );
}

export function Screen({
  title,
  refresh,
  refreshing = false,
  children,
}: {
  title: string;
  refresh?: () => Promise<void>;
  refreshing?: boolean;
  children: ReactNode;
}) {
  return (
    <ScreenFrame>
      <ScrollView
        style={styles.scroll}
        contentContainerStyle={styles.content}
        refreshControl={useRefreshControl(refresh, refreshing)}
        {...scrollExtras}
      >
        <ScreenHeading
          title={title}
          refresh={refresh}
          refreshing={refreshing}
        />
        {children}
      </ScrollView>
    </ScreenFrame>
  );
}

export function PagedList<T>({
  title,
  refresh,
  refreshing = false,
  data,
  keyExtractor,
  renderItem,
  extraData,
  header,
  footer,
}: {
  title: string;
  refresh?: () => Promise<void>;
  refreshing?: boolean;
  data: readonly T[];
  keyExtractor: (item: T, index: number) => string;
  renderItem: (item: T, index: number) => ReactNode;
  extraData?: unknown;
  header?: ReactNode;
  footer?: ReactNode;
}) {
  const renderRow = useCallback(
    ({ item, index }: { item: T; index: number }) => renderItem(item, index),
    [renderItem],
  );
  return (
    <ScreenFrame>
      <FlatList
        style={styles.scroll}
        data={data}
        keyExtractor={keyExtractor}
        extraData={extraData}
        renderItem={renderRow}
        initialNumToRender={10}
        maxToRenderPerBatch={8}
        updateCellsBatchingPeriod={50}
        windowSize={7}
        removeClippedSubviews={Platform.OS === "android"}
        contentContainerStyle={[styles.content, styles.listContent]}
        refreshControl={useRefreshControl(refresh, refreshing)}
        ListHeaderComponent={
          <View
            style={
              data.length > 0 ? styles.listHeaderSpaced : styles.listHeader
            }
          >
            <ScreenHeading
              title={title}
              refresh={refresh}
              refreshing={refreshing}
            />
            {header}
          </View>
        }
        ListFooterComponent={
          footer ? <View style={styles.listFooter}>{footer}</View> : undefined
        }
        {...scrollExtras}
      />
    </ScreenFrame>
  );
}

export function Field({ label, ...props }: TextInputProps & { label: string }) {
  const colours = usePalette();
  const [focused, setFocused] = useState(false);
  return (
    <View style={{ gap: 5 }}>
      <Copy variant="label" tone="secondary">
        {label}
      </Copy>
      <TextInput
        {...props}
        accessibilityLabel={label}
        autoCapitalize="none"
        autoCorrect={false}
        placeholderTextColor={colours.muted}
        selectionColor={colours.brand}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        style={[
          styles.input,
          {
            color: colours.ink,
            borderColor: focused ? colours.brand : colours.control,
            backgroundColor: colours.card,
          },
        ]}
      />
    </View>
  );
}

export function Card({ children }: { children: ReactNode }) {
  const colours = usePalette();
  return (
    <View
      style={[
        styles.card,
        { backgroundColor: colours.card, borderColor: colours.line },
      ]}
    >
      {children}
    </View>
  );
}

export function failureTitle(
  offline: boolean,
  hasData: boolean,
  cached: string,
  unavailable: string,
) {
  if (!offline) return hasData ? cached : unavailable;
  return hasData ? `You are offline. ${cached}` : "You are offline";
}

export function frameStyle(
  first: boolean,
  last: boolean,
  colours: { card: string; line: string },
): ViewStyle {
  return {
    backgroundColor: colours.card,
    borderColor: colours.line,
    borderLeftWidth: 1,
    borderRightWidth: 1,
    borderTopWidth: first ? 1 : 0,
    borderBottomWidth: last ? 1 : 0,
    borderTopLeftRadius: first ? 14 : 0,
    borderTopRightRadius: first ? 14 : 0,
    borderBottomLeftRadius: last ? 14 : 0,
    borderBottomRightRadius: last ? 14 : 0,
    overflow: "hidden",
  };
}

export function uniqueKeys<T>(items: readonly T[], id: (item: T) => string) {
  const seen = new Map<string, number>();
  return items.map((item) => {
    const base = id(item);
    const count = seen.get(base) ?? 0;
    seen.set(base, count + 1);
    return { item, key: count === 0 ? base : `${base}#${count}` };
  });
}

export function Row({
  children,
  onPress,
  first = false,
  label,
}: {
  children: ReactNode;
  onPress?: () => void;
  first?: boolean;
  label?: string;
}) {
  const colours = usePalette();
  const [focused, setFocused] = useState(false);
  const border = {
    borderTopWidth: first ? 0 : 1,
    borderTopColor: colours.line,
  };
  if (!onPress) return <View style={[styles.row, border]}>{children}</View>;

  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      onPress={onPress}
      onFocus={() => setFocused(true)}
      onBlur={() => setFocused(false)}
      style={({ pressed }) => [
        styles.row,
        border,
        {
          backgroundColor:
            focused || pressed ? colours.brandSoft : colours.card,
        },
      ]}
    >
      {children}
      <Icon name="next" colour={colours.muted} size={17} />
    </Pressable>
  );
}

export function Notice({
  title,
  children,
  darken = false,
  retry,
}: {
  title: string;
  children?: ReactNode;
  darken?: boolean;
  retry?: () => void;
}) {
  const colours = usePalette();
  useAnnounce(title);
  return (
    <View
      accessibilityRole={darken ? "alert" : undefined}
      style={[
        styles.notice,
        {
          backgroundColor: darken ? colours.badSoft : colours.wash,
          borderColor: colours.line,
        },
      ]}
    >
      <Copy
        variant="label"
        tone={darken ? "bad" : "ink"}
        accessibilityLiveRegion={darken ? "assertive" : "polite"}
      >
        {title}
      </Copy>
      {children ? (
        <Copy variant="small" tone="secondary">
          {children}
        </Copy>
      ) : null}
      {retry ? <Button label="Try again" onPress={retry} /> : null}
    </View>
  );
}

// boards are in-tab state, not routes, so android back has to close them
export function useBack(onBack: () => void) {
  useFocusEffect(
    useCallback(() => {
      const sub = BackHandler.addEventListener("hardwareBackPress", () => {
        onBack();
        return true;
      });
      return () => sub.remove();
    }, [onBack]),
  );
}

// accessibilityLiveRegion is android only, so ios needs an explicit announcement
export function useAnnounce(message: string | null | undefined) {
  useEffect(() => {
    if (message && Platform.OS === "ios")
      AccessibilityInfo.announceForAccessibility(message);
  }, [message]);
}

export function useReducedMotion() {
  const [reduced, setReduced] = useState(true);
  useEffect(() => {
    let active = true;
    if (Platform.OS === "web" && typeof window !== "undefined") {
      const query = window.matchMedia("(prefers-reduced-motion: reduce)");
      const update = () => setReduced(query.matches);
      update();
      query.addEventListener("change", update);
      return () => query.removeEventListener("change", update);
    }
    void AccessibilityInfo.isReduceMotionEnabled().then((value) => {
      if (active) setReduced(value);
    });
    const subscription = AccessibilityInfo.addEventListener(
      "reduceMotionChanged",
      setReduced,
    );
    return () => {
      active = false;
      subscription.remove();
    };
  }, []);
  return reduced;
}

export function Skeleton({
  label,
  mapHeight,
}: {
  label: string;
  mapHeight?: number;
}) {
  const colours = usePalette();
  const reduced = useReducedMotion();
  const [slow, setSlow] = useState(false);
  const [progress] = useState(() => new Animated.Value(0));

  useEffect(() => {
    const timeout = setTimeout(() => setSlow(true), 3000);
    return () => clearTimeout(timeout);
  }, []);

  useEffect(() => {
    if (reduced || slow) return;
    const wave = Animated.loop(
      Animated.timing(progress, {
        toValue: 1,
        duration: 1250,
        easing: Easing.linear,
        useNativeDriver: Platform.OS !== "web",
        isInteraction: false,
      }),
    );
    wave.start();
    return () => {
      wave.stop();
      progress.setValue(0);
    };
  }, [progress, reduced, slow]);

  const shimmer = (
    <Animated.View
      style={{
        width: 70,
        height: "100%",
        backgroundColor: colours.wash,
        opacity: 0.65,
        transform: [
          {
            translateX: progress.interpolate({
              inputRange: [0, 1],
              outputRange: [-90, 640],
            }),
          },
        ],
      }}
    />
  );

  return (
    <View
      accessible
      accessibilityLabel={label}
      accessibilityRole="progressbar"
      accessibilityState={{ busy: true }}
    >
      {mapHeight ? (
        <View
          style={{
            height: mapHeight,
            overflow: "hidden",
            backgroundColor: colours.map,
          }}
        >
          {!reduced && !slow ? shimmer : null}
        </View>
      ) : (
        <Card>
          {[0, 1, 2].map((row) => (
            <Row key={row} first={row === 0}>
              <View
                style={{
                  height: 12,
                  width: row === 1 ? "62%" : "46%",
                  backgroundColor: colours.line,
                  borderRadius: 4,
                  overflow: "hidden",
                }}
              >
                {!reduced && !slow ? shimmer : null}
              </View>
            </Row>
          ))}
        </Card>
      )}
      {slow ? (
        <Copy variant="small" tone="secondary" accessibilityLiveRegion="polite">
          {label}…
        </Copy>
      ) : null}
    </View>
  );
}

function useAppState() {
  const [state, setState] = useState<AppStateStatus>(readAppPhase);
  useEffect(() => {
    const subscription = AppState.addEventListener("change", setState);
    return () => subscription.remove();
  }, []);
  return state;
}

export function useNow(interval = 30_000) {
  const state = useAppState();
  const [now, setNow] = useState(Date.now);
  const wasPaused = useRef(pollingPaused(state));
  useEffect(() => {
    if (pollingPaused(state)) {
      wasPaused.current = true;
      return;
    }
    const resumed = wasPaused.current;
    wasPaused.current = false;
    const kick = resumed ? setTimeout(() => setNow(Date.now()), 0) : undefined;
    const timer = setInterval(() => setNow(Date.now()), interval);
    return () => {
      if (kick !== undefined) clearTimeout(kick);
      clearInterval(timer);
    };
  }, [interval, state]);
  return now;
}

// riders think in minutes until it leaves, not clock times
export function dueText(minutes: number) {
  if (minutes <= 0) return "Due";
  if (minutes < 60) return `in ${minutes} min`;
  return null;
}

export function Delay({
  minutes,
  cancelled = false,
  scheduled = false,
  gone,
}: {
  minutes: number | null;
  cancelled?: boolean;
  scheduled?: boolean;
  gone?: "Departed" | "Arrived";
}) {
  const label = cancelled
    ? "Cancelled"
    : gone
      ? gone
      : minutes == null
        ? scheduled
          ? "No live delay"
          : "No estimate"
        : minutes > 0
          ? `+${minutes} min`
          : minutes < 0
            ? `${Math.abs(minutes)} min early`
            : "On time";

  return (
    <Figures
      variant="small"
      tone={
        cancelled
          ? "bad"
          : gone
            ? "secondary"
            : (minutes ?? 0) >= 15
              ? "bad"
              : (minutes ?? 0) > 0
                ? "warn"
                : minutes === 0
                  ? "ok"
                  : "secondary"
      }
      style={{ textAlign: "right", maxWidth: "30%" }}
    >
      {label}
    </Figures>
  );
}
