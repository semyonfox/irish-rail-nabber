import { useState } from "react";
import { View } from "react-native";

import { deadlineFor, parseTime } from "./arrive-by";
import { dayLabel } from "./trip";
import { Button, Copy, Field } from "./ui";

const skippedTime = "The clocks go forward then. Choose another time.";

export function ArriveByField({
  time,
  deadline,
  now,
  saving,
  onTime,
}: {
  time?: string;
  deadline: string | null;
  now: number;
  saving: boolean;
  onTime: (value?: string) => void;
}) {
  const [draft, setDraft] = useState<string>();
  const [error, setError] = useState<string>();
  const tomorrow = deadline && dayLabel(deadline, now) === "Tomorrow";

  function apply() {
    const value = parseTime(draft ?? "");
    if (!value) {
      setError(
        "Enter a 24-hour time from 00:00 to 23:59, for example 0900 or 9:00.",
      );
      return;
    }
    if (!deadlineFor(value, now)) {
      setError(skippedTime);
      return;
    }
    onTime(value);
    setDraft(undefined);
  }

  return draft === undefined ? (
    <View style={{ gap: 6 }}>
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
        <Button
          label={
            time
              ? `Arrive by ${time}${tomorrow ? " tomorrow" : ""}`
              : "Arrive by…"
          }
          selected={!!time}
          disabled={saving}
          onPress={() => {
            setDraft(time ?? "");
            setError(undefined);
          }}
        />
        {time ? (
          <Button
            label="Clear"
            disabled={saving}
            onPress={() => onTime(undefined)}
          />
        ) : null}
      </View>
      {time && !deadline ? (
        <Copy tone="bad" variant="small">
          {skippedTime}
        </Copy>
      ) : null}
    </View>
  ) : (
    <View style={{ gap: 8 }}>
      <Field
        label="Arrive by (Irish time)"
        value={draft}
        autoFocus
        placeholder="09:00"
        keyboardType="number-pad"
        returnKeyType="done"
        selectTextOnFocus
        onChangeText={(text) => {
          setDraft(text);
          setError(undefined);
        }}
        onSubmitEditing={apply}
      />
      {error ? (
        <Copy variant="small" tone="bad" accessibilityLiveRegion="polite">
          {error}
        </Copy>
      ) : null}
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
        <Button label="Set time" primary onPress={apply} />
        <Button label="Cancel" onPress={() => setDraft(undefined)} />
      </View>
    </View>
  );
}
