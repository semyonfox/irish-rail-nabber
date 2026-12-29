import type { ReactNode } from "react";
import {
  PanResponder,
  Pressable,
  ScrollView,
  StyleSheet,
  useWindowDimensions,
  View,
} from "react-native";

import { usePalette } from "./theme";
import { Button, Copy, useAnnounce } from "./ui";

// the pop-up over a map. small by default so the map stays useful, and it
// opens up by a drag or a tap on the handle
export function Sheet({
  title,
  detail,
  back,
  expanded,
  onExpand,
  onClose,
  children,
}: {
  title: string;
  detail?: ReactNode;
  back?: { label: string; onPress: () => void };
  // left out when there is nothing more to show
  expanded?: boolean;
  onExpand?: (expanded: boolean) => void;
  onClose: () => void;
  children?: ReactNode;
}) {
  const colours = usePalette();
  const { height } = useWindowDimensions();
  useAnnounce(title);
  const drag = PanResponder.create({
    onMoveShouldSetPanResponder: (_, { dx, dy }) =>
      Math.abs(dy) > 8 && Math.abs(dy) > Math.abs(dx),
    onPanResponderTerminationRequest: () => false,
    onPanResponderRelease: (_, { dy }) => {
      if (dy < -24) onExpand?.(true);
      else if (dy > 24) {
        if (expanded) onExpand?.(false);
        else onClose();
      }
    },
  });
  return (
    <View
      style={[
        styles.sheet,
        {
          backgroundColor: colours.paper,
          borderColor: colours.line,
          maxHeight: height * (expanded ? 0.68 : 0.42),
        },
      ]}
    >
      <View {...drag.panHandlers}>
        {onExpand ? (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={expanded ? "Show less" : "Show more"}
            accessibilityState={{ expanded }}
            onPress={() => onExpand(!expanded)}
            hitSlop={{ top: 12, bottom: 4 }}
            style={styles.handle}
          >
            {({ pressed }) => (
              <View
                style={[
                  styles.grip,
                  {
                    backgroundColor: pressed ? colours.brand : colours.control,
                  },
                ]}
              />
            )}
          </Pressable>
        ) : (
          <View style={{ height: 14 }} />
        )}
        <View style={styles.header}>
          {back ? (
            <Button label={back.label} icon="back" onPress={back.onPress} />
          ) : null}
          <View style={{ flex: 1 }}>
            <Copy
              variant="section"
              accessibilityRole="header"
              numberOfLines={2}
            >
              {title}
            </Copy>
            {typeof detail === "string" ? (
              <Copy variant="small" tone="secondary">
                {detail}
              </Copy>
            ) : (
              detail
            )}
          </View>
          <Button label="Close" icon="close" onPress={onClose} />
        </View>
      </View>
      {children ? (
        <ScrollView
          style={{ flexGrow: 0, flexShrink: 1 }}
          contentContainerStyle={styles.content}
        >
          {children}
        </ScrollView>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  sheet: {
    width: "100%",
    maxWidth: 640,
    alignSelf: "center",
    borderTopLeftRadius: 18,
    borderTopRightRadius: 18,
    borderWidth: 1,
    borderBottomWidth: 0,
    boxShadow: "0 -2px 12px rgba(0, 0, 0, 0.16)",
  },
  handle: { height: 22, alignItems: "center", justifyContent: "center" },
  grip: { width: 40, height: 4, borderRadius: 2 },
  header: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingHorizontal: 16,
    paddingBottom: 12,
  },
  content: { paddingHorizontal: 16, paddingBottom: 16, gap: 12 },
});
