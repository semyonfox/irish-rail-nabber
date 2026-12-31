import { useState } from "react";
import { View } from "react-native";

import type { SavedStation } from "../src/saved-stations";
import {
  StationBoard,
  useStationBoard,
  type BoardTrain,
} from "../src/station-board";
import { StationSearch, useStations } from "../src/station-search";
import { TrainJourney } from "../src/train-journey";
import { Button, Copy, Figures, Screen, useBack } from "../src/ui";

function TrainScreen({
  train,
  onBack,
}: {
  train: BoardTrain;
  onBack: () => void;
}) {
  useBack(onBack);
  return (
    <Screen title="Stations">
      <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
        <Copy variant="section" accessibilityRole="header" style={{ flex: 1 }}>
          Train {train.trainCode}
        </Copy>
        <Button label="Back to board" onPress={onBack} />
      </View>
      <TrainJourney
        trainCode={train.trainCode}
        trainDate={train.trainDate}
        cancelled={train.cancelled}
      />
    </Screen>
  );
}

function RailBoard({
  station,
  onBack,
}: {
  station: SavedStation;
  onBack: () => void;
}) {
  useBack(onBack);
  const [train, setTrain] = useState<BoardTrain>();
  const board = useStationBoard(station);

  if (train)
    return <TrainScreen train={train} onBack={() => setTrain(undefined)} />;

  return (
    <Screen
      title="Stations"
      refresh={board.refresh}
      refreshing={board.refreshing}
    >
      <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
        <View style={{ flex: 1 }}>
          <Copy variant="section" accessibilityRole="header">
            {station.stationDesc}
          </Copy>
          <Figures variant="small" tone="secondary">
            {station.stationCode}
          </Figures>
        </View>
        <Button label="Change station" onPress={onBack} />
      </View>
      <StationBoard station={station} board={board} onTrain={setTrain} />
    </Screen>
  );
}

export default function Stations() {
  const [station, setStation] = useState<SavedStation | null>(null);
  const [search, setSearch] = useState("");
  // held here so picking a station and coming back doesn't refetch the list
  const list = useStations();

  return station ? (
    <RailBoard station={station} onBack={() => setStation(null)} />
  ) : (
    <Screen
      title="Stations"
      refresh={list.refresh}
      refreshing={list.refreshing}
    >
      <StationSearch
        list={list}
        search={search}
        setSearch={setSearch}
        onSelect={setStation}
      />
    </Screen>
  );
}
