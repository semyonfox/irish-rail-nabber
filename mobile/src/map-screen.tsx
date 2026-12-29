import { useEffect, useRef, type ComponentRef, type ReactNode } from "react";
import {
  AccessibilityInfo,
  Linking,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { Icon, type paths } from "./icons";
import type { VehicleMapProps } from "./map-data";
import { usePalette } from "./theme";
import { Button, Copy, Notice } from "./ui";
import VehicleMap, { credits } from "./vehicle-map";

type Shortcut = {
  key: string;
  label: string;
  icon: keyof typeof paths;
  onPress: () => void;
};

export function MapScreen({
  map,
  search,
  shortcuts = [],
  status,
  problem,
  onRefresh,
  refreshing,
  reframe,
  sheet,
  tall = false,
  sources = [],
}: {
  map: Omit<VehicleMapProps, "covered">;
  search: { label: string; hint: string; onPress: () => void };
  shortcuts?: Shortcut[];
  status: string;
  // the sheet says it itself, where it can't cover the vehicle
  problem?: { title: string; detail: string };
  onRefresh: () => Promise<void>;
  refreshing: boolean;
  reframe: { label: string; onPress: () => void };
  sheet?: ReactNode;
  // an opened-up sheet leaves no room for the buttons beside it
  tall?: boolean;
  sources?: readonly (readonly [name: string, url: string])[];
}) {
  const colours = usePalette();
  const { top } = useSafeAreaInsets();
  const searchBar = useRef<ComponentRef<typeof View>>(null);
  const open = Boolean(sheet);
  const wasOpen = useRef(open);
  // a screen reader loses its place when the sheet goes
  useEffect(() => {
    if (wasOpen.current && !open && searchBar.current && Platform.OS !== "web")
      AccessibilityInfo.sendAccessibilityEvent(searchBar.current, "focus");
    wasOpen.current = open;
  }, [open]);
  const surface = {
    backgroundColor: colours.card,
    borderColor: colours.lineStrong,
  };
  return (
    <View style={{ flex: 1, backgroundColor: colours.map }}>
      <VehicleMap
        {...map}
        covered={{
          top: top + (shortcuts.length ? 124 : 72),
          bottom: sheet ? 260 : 60,
        }}
      />
      <View style={[styles.top, { paddingTop: top + 8 }]}>
        <Pressable
          ref={searchBar}
          accessibilityRole="button"
          accessibilityLabel={`${search.label}. ${search.hint}`}
          onPress={search.onPress}
          style={({ pressed }) => [
            styles.search,
            styles.raised,
            surface,
            pressed && { backgroundColor: colours.brandSoft },
          ]}
        >
          <Icon name="search" colour={colours.brand} />
          <View style={{ flex: 1 }}>
            <Copy variant="label" numberOfLines={1}>
              {search.label}
            </Copy>
            <Copy
              variant="small"
              tone="secondary"
              numberOfLines={1}
              style={{ fontSize: 13, lineHeight: 17 }}
            >
              {search.hint}
            </Copy>
          </View>
        </Pressable>
        {shortcuts.length ? (
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            keyboardShouldPersistTaps="handled"
            style={{ flexGrow: 0 }}
            contentContainerStyle={styles.shortcuts}
          >
            {shortcuts.map(({ key, label, icon, onPress }) => (
              <Pressable
                key={key}
                accessibilityRole="button"
                onPress={onPress}
                style={({ pressed }) => [
                  styles.shortcut,
                  styles.raised,
                  surface,
                  pressed && { backgroundColor: colours.brandSoft },
                ]}
              >
                <Icon name={icon} colour={colours.brand} size={16} />
                <Copy variant="label">{label}</Copy>
              </Pressable>
            ))}
          </ScrollView>
        ) : null}
      </View>
      <View style={styles.bottom}>
        {!tall ? (
          <View style={styles.tools}>
            <View style={{ flex: 1, gap: 8, alignItems: "flex-start" }}>
              {problem && !sheet ? (
                <Notice title={problem.title} darken retry={onRefresh}>
                  {problem.detail}
                </Notice>
              ) : null}
              {!sheet && !problem ? (
                <View style={[styles.status, styles.raised, surface]}>
                  <Copy
                    variant="small"
                    accessibilityLiveRegion="polite"
                    style={{ flexShrink: 1 }}
                  >
                    {status}
                  </Copy>
                </View>
              ) : null}
            </View>
            <View style={{ gap: 8 }}>
              <View style={[styles.tool, styles.raised]}>
                <Button
                  label="Refresh positions"
                  icon="refresh"
                  busy={refreshing}
                  onPress={() => void onRefresh()}
                />
              </View>
              <View style={[styles.tool, styles.raised]}>
                <Button
                  label={reframe.label}
                  icon="frame"
                  onPress={reframe.onPress}
                />
              </View>
            </View>
          </View>
        ) : null}
        <View style={[styles.credits, { backgroundColor: colours.card }]}>
          {[...credits, ...sources].map(([name, url]) => (
            <Copy
              key={name}
              accessibilityRole="link"
              onPress={() => void Linking.openURL(url)}
              maxFontSizeMultiplier={1.3}
              style={{ fontSize: 11, lineHeight: 16 }}
            >
              {name}
            </Copy>
          ))}
        </View>
        {sheet}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  raised: { boxShadow: "0 2px 8px rgba(0, 0, 0, 0.16)" },
  top: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    gap: 8,
    pointerEvents: "box-none",
  },
  search: {
    minHeight: 56,
    marginHorizontal: 12,
    paddingHorizontal: 16,
    paddingVertical: 8,
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    borderRadius: 28,
    borderWidth: 1,
  },
  shortcuts: { gap: 8, paddingHorizontal: 12, paddingBottom: 10 },
  shortcut: {
    minHeight: 44,
    paddingHorizontal: 14,
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    borderRadius: 22,
    borderWidth: 1,
  },
  bottom: {
    position: "absolute",
    left: 0,
    right: 0,
    bottom: 0,
    pointerEvents: "box-none",
  },
  tools: {
    flexDirection: "row",
    alignItems: "flex-end",
    gap: 12,
    paddingHorizontal: 12,
    paddingBottom: 8,
    pointerEvents: "box-none",
  },
  status: {
    minHeight: 44,
    maxWidth: "100%",
    paddingHorizontal: 14,
    paddingVertical: 8,
    justifyContent: "center",
    borderRadius: 22,
    borderWidth: 1,
  },
  tool: { borderRadius: 8 },
  credits: {
    alignSelf: "flex-end",
    flexDirection: "row",
    flexWrap: "wrap",
    columnGap: 6,
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderTopLeftRadius: 6,
  },
});
