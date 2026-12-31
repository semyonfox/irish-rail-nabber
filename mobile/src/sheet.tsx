import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Animated,
  PanResponder,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  useWindowDimensions,
  View,
} from "react-native";

import { usePalette } from "./theme";
import { Button, Copy, useAnnounce, useReducedMotion } from "./ui";

const useNativeDriver = Platform.OS !== "web";
// how fast a flick is, in px per ms
const flick = 0.5;

// the pop-up over a map. small by default so the map stays useful, and it
// opens up by a drag or a tap on the handle. a drag down on the top bar closes it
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
  const reduced = useReducedMotion();
  const [offset] = useState(() => new Animated.Value(0));
  const size = useRef(0);
  const release = useRef((_dy: number, _vy: number) => {});
  useEffect(() => {
    const settle = () =>
      Animated.spring(offset, {
        toValue: 0,
        bounciness: 0,
        useNativeDriver,
      }).start();
    release.current = (dy, vy) => {
      if (vy > flick || dy > size.current * (expanded ? 0.5 : 0.33)) {
        if (reduced) return onClose();
        Animated.timing(offset, {
          toValue: size.current,
          duration: 180,
          useNativeDriver,
        }).start(({ finished }) => finished && onClose());
        return;
      }
      if (dy > 48 && expanded) {
        offset.setValue(0);
        onExpand?.(false);
        return;
      }
      if (dy < -24 || vy < -flick) onExpand?.(true);
      if (reduced) offset.setValue(0);
      else settle();
    };
  }, [expanded, offset, onClose, onExpand, reduced]);
  useEffect(() => () => offset.stopAnimation(), [offset]);
  // one responder for the life of the sheet, a refresh would restart the drag
  // eslint-disable-next-line react-hooks/refs -- only read once a drag ends
  const [drag] = useState(() =>
    PanResponder.create({
      onMoveShouldSetPanResponder: (_, { dx, dy }) =>
        Math.abs(dy) > 8 && Math.abs(dy) > Math.abs(dx),
      onPanResponderTerminationRequest: () => false,
      onPanResponderMove: (_, { dy }) => offset.setValue(Math.max(0, dy)),
      onPanResponderRelease: (_, { dy, vy }) => release.current(dy, vy),
      onPanResponderTerminate: () => release.current(0, 0),
    }),
  );
  return (
    <Animated.View
      onLayout={({ nativeEvent }) => {
        size.current = nativeEvent.layout.height;
      }}
      onAccessibilityEscape={onClose}
      style={[
        styles.sheet,
        {
          backgroundColor: colours.paper,
          borderColor: colours.line,
          maxHeight: height * (expanded ? 0.68 : 0.42),
          transform: [{ translateY: offset }],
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
          <View style={styles.handle}>
            <View style={[styles.grip, { backgroundColor: colours.control }]} />
          </View>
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
    </Animated.View>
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
